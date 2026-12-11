"""Windows process sampling and executable metadata."""
import ctypes as c
from ctypes import wintypes as w
from hashlib import file_digest
import os
import platform
import struct
import sys

TH32CS_SNAPPROCESS = 2
PROCESS_READ = 0x1000 | 0x0010


class ProcessEntry(c.Structure):
    _fields_ = [
        ("size", w.DWORD), ("usage", w.DWORD), ("pid", w.DWORD),
        ("heap", c.c_size_t), ("module", w.DWORD), ("threads", w.DWORD),
        ("parent", w.DWORD), ("priority", w.LONG), ("flags", w.DWORD),
        ("name", c.c_wchar * 260),
    ]


class IoCounters(c.Structure):
    _fields_ = [(name, c.c_ulonglong) for name in (
        "read_operations", "write_operations", "other_operations",
        "read_bytes", "write_bytes", "other_bytes",
    )]


class MemoryCounters(c.Structure):
    _fields_ = [("size", w.DWORD), ("faults", w.DWORD)] + [
        (name, c.c_size_t) for name in (
            "peak_working_set", "working_set", "peak_paged_pool", "paged_pool",
            "peak_nonpaged_pool", "nonpaged_pool", "pagefile", "peak_pagefile",
        )
    ]


def bind(library, name, result, *args):
    api = getattr(library, name)
    api.restype = result
    api.argtypes = args
    return api


class Windows:
    def __init__(self):
        kernel = c.WinDLL("kernel32", use_last_error=True)
        user = c.WinDLL("user32", use_last_error=True)
        self.snapshot = bind(kernel, "CreateToolhelp32Snapshot", w.HANDLE, w.DWORD, w.DWORD)
        entry = c.POINTER(ProcessEntry)
        self.first = bind(kernel, "Process32FirstW", w.BOOL, w.HANDLE, entry)
        self.next = bind(kernel, "Process32NextW", w.BOOL, w.HANDLE, entry)
        self.open = bind(kernel, "OpenProcess", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
        self.close = bind(kernel, "CloseHandle", w.BOOL, w.HANDLE)
        self.times = bind(kernel, "GetProcessTimes", w.BOOL, w.HANDLE,
                          *([c.POINTER(w.FILETIME)] * 4))
        self.memory = bind(c.WinDLL("psapi"), "GetProcessMemoryInfo", w.BOOL,
                           w.HANDLE, c.POINTER(MemoryCounters), w.DWORD)
        self.io = bind(kernel, "GetProcessIoCounters", w.BOOL, w.HANDLE, c.POINTER(IoCounters))
        self.window_callback = c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
        self.enum = bind(user, "EnumWindows", w.BOOL, self.window_callback, w.LPARAM)
        self.visible = bind(user, "IsWindowVisible", w.BOOL, w.HWND)
        self.hung = bind(user, "IsHungAppWindow", w.BOOL, w.HWND)
        self.pid = bind(user, "GetWindowThreadProcessId", w.DWORD, w.HWND, c.POINTER(w.DWORD))

    def related(self, root):
        pairs = []
        handle = self.snapshot(TH32CS_SNAPPROCESS, 0)
        if handle == c.c_void_p(-1).value:
            return {root}
        try:
            entry = ProcessEntry(size=c.sizeof(ProcessEntry))
            more = self.first(handle, c.byref(entry))
            while more:
                pairs.append((entry.pid, entry.parent))
                more = self.next(handle, c.byref(entry))
        finally:
            self.close(handle)
        pids = {root}
        while True:
            expanded = pids | {pid for pid, parent in pairs if parent in pids}
            if expanded == pids:
                return pids
            pids = expanded

    def windows(self, pids):
        found = []

        @self.window_callback
        def visit(hwnd, _):
            pid = w.DWORD()
            self.pid(hwnd, c.byref(pid))
            if pid.value in pids and self.visible(hwnd):
                found.append((hwnd, bool(self.hung(hwnd))))
            return True

        self.enum(visit, 0)
        return found

    def usage(self, pids, cpu, io):
        total_rss = 0
        readable = False
        for pid in pids:
            handle = self.open(PROCESS_READ, False, pid)
            if not handle:
                continue
            try:
                times = [w.FILETIME() for _ in range(4)]
                if self.times(handle, *(c.byref(t) for t in times)):
                    cpu[pid] = sum((t.dwHighDateTime << 32) | t.dwLowDateTime for t in times[2:])
                counters = IoCounters()
                if self.io(handle, c.byref(counters)):
                    io[pid] = (counters.read_bytes, counters.write_bytes)
                memory = MemoryCounters(size=c.sizeof(MemoryCounters))
                if self.memory(handle, c.byref(memory), memory.size):
                    readable = True
                    total_rss += memory.working_set
            finally:
                self.close(handle)
        return total_rss if readable else None


def product_metadata(path):
    with path.open("rb") as file:
        if file.read(2) != b"MZ":
            raise ValueError("Expected a Windows PE executable")
        file.seek(60)
        offset, = struct.unpack("<I", file.read(4))
        file.seek(offset)
        signature, machine = struct.unpack("<4sH", file.read(6))
        if signature != b"PE\0\0":
            raise ValueError("Invalid PE signature")
        file.seek(0)
        digest = file_digest(file, "sha256").hexdigest()

    api = c.WinDLL("version")
    size = bind(api, "GetFileVersionInfoSizeW", w.DWORD, w.LPCWSTR, c.POINTER(w.DWORD))
    read = bind(api, "GetFileVersionInfoW", w.BOOL, w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID)
    query = bind(api, "VerQueryValueW", w.BOOL, w.LPCVOID, w.LPCWSTR,
                 c.POINTER(w.LPVOID), c.POINTER(w.UINT))
    length = size(str(path), None)
    metadata = {
        "path": str(path), "bytes": path.stat().st_size, "sha256": digest,
        "architecture": {0x14c: "x86", 0x8664: "x64", 0xaa64: "ARM64"}.get(machine, hex(machine)),
    }
    if length:
        buffer = c.create_string_buffer(length)
        if read(str(path), 0, length, buffer):
            def field(key):
                pointer, count = w.LPVOID(), w.UINT()
                if query(buffer, key, c.byref(pointer), c.byref(count)) and pointer.value:
                    return pointer.value, count.value
                return None, 0

            pointer, count = field("\\")
            if pointer and count >= 24:
                fixed = struct.unpack("<6I", c.string_at(pointer, 24))
                for label, high, low in (("file_version", fixed[2], fixed[3]),
                                          ("product_version", fixed[4], fixed[5])):
                    metadata[label] = ".".join(map(str, (high >> 16, high & 65535,
                                                         low >> 16, low & 65535)))
            pointer, count = field(r"\VarFileInfo\Translation")
            translations = list(struct.iter_unpack("<HH", c.string_at(pointer, count))) if pointer and count % 4 == 0 else []
            for lang, codepage in translations or [(0x409, 1200)]:
                for key in ("ProductName", "FileDescription", "FileVersion", "ProductVersion"):
                    pointer, _ = field(fr"\StringFileInfo\{lang:04x}{codepage:04x}\{key}")
                    if pointer:
                        metadata.setdefault(key, c.wstring_at(pointer))
    return metadata


def system_info():
    import winreg

    win = sys.getwindowsversion()
    windows = dict(major=win.major, minor=win.minor, build=win.build, architecture=platform.machine())
    cpu = {}
    for key, names, values in (
        (r"SOFTWARE\Microsoft\Windows NT\CurrentVersion",
         ("ProductName", "EditionID", "DisplayVersion", "CurrentBuildNumber", "UBR"), windows),
        (r"HARDWARE\DESCRIPTION\System\CentralProcessor\0", ("ProcessorNameString",), cpu),
    ):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key, 0,
                                winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as registry:
                for name in names:
                    try:
                        values[name] = winreg.QueryValueEx(registry, name)[0]
                    except OSError:
                        pass
        except OSError:
            pass
    build = str(windows.get("CurrentBuildNumber", win.build))
    if win.product_type == 1 and build.isdigit():
        number = int(build)
        windows["desktop_family"] = "Windows 11" if number >= 22000 else "Windows 10" if number >= 10240 else None
    user = c.WinDLL("user32")
    awareness = getattr(user, "SetProcessDPIAware", None)
    if awareness:
        awareness()
    dpi = getattr(user, "GetDpiForSystem", None)
    screen = {"width_px": user.GetSystemMetrics(0), "height_px": user.GetSystemMetrics(1),
              "system_dpi": dpi() if dpi else None}
    if screen["system_dpi"]:
        screen["scale_percent"] = round(screen["system_dpi"] * 100 / 96)
    memory = c.c_ulonglong()
    installed = getattr(c.WinDLL("kernel32"), "GetPhysicallyInstalledSystemMemory", None)
    ram = memory.value * 1024 if installed and installed(c.byref(memory)) else None
    cpu["logical_processors"] = os.cpu_count()
    kernel = c.WinDLL("kernel32")
    get_cores = bind(kernel, "GetLogicalProcessorInformationEx", w.BOOL, w.DWORD, w.LPVOID,
                     c.POINTER(w.DWORD))
    length = w.DWORD()
    get_cores(0, None, c.byref(length))
    if length.value:
        buffer = c.create_string_buffer(length.value)
        if get_cores(0, buffer, c.byref(length)):
            offset, cores = 0, 0
            while offset + 8 <= length.value:
                _, size = struct.unpack_from("<II", buffer, offset)
                if size < 8 or offset + size > length.value:
                    break
                offset += size
                cores += 1
            if offset == length.value:
                cpu["physical_cores_visible"] = cores
    return {"windows": windows, "cpu": cpu, "screen": screen, "installed_ram_bytes": ram}
