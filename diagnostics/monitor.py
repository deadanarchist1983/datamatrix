"""Launch a Windows application normally and record its entire session."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import time

from windows import Windows, product_metadata, system_info

VERSION = "2.0.0"
EXPORT_EXTENSIONS = {".pdf", ".png", ".zpl"}


def now():
    return datetime.now(timezone.utc)


def write(log, event, **fields):
    record = {"time_utc": now().isoformat(timespec="milliseconds"), "event": event, **fields}
    log.write(json.dumps(record, ensure_ascii=False) + "\n")
    log.flush()


class ExportWatcher:
    def __init__(self, folders):
        self.folders = folders
        self.files = self.snapshot()
        self.ids = {}

    def snapshot(self):
        result = {}
        for folder in self.folders:
            try:
                with os.scandir(folder) as entries:
                    for entry in entries:
                        if Path(entry.name).suffix.lower() not in EXPORT_EXTENSIONS:
                            continue
                        try:
                            if entry.is_file(follow_symlinks=False):
                                stat = entry.stat(follow_symlinks=False)
                                result[Path(entry.path)] = (stat.st_mtime_ns, stat.st_size)
                        except OSError:
                            continue
            except OSError:
                continue
        return result

    def poll(self, log, elapsed):
        current = self.snapshot()
        for path, state in current.items():
            previous = self.files.get(path)
            if previous != state:
                file_id = self.ids.setdefault(path, len(self.ids) + 1)
                write(log, "file_observed", elapsed_ms=elapsed, file_id=file_id,
                      extension=path.suffix.lower(), bytes=state[1],
                      change="created" if previous is None else "changed")
        self.files = current


def downloads():
    import winreg

    try:
        key = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as registry:
            value, kind = winreg.QueryValueEx(registry, "{374DE290-123F-4565-9164-39C4925E467B}")
            path = Path(winreg.ExpandEnvironmentStrings(value) if kind == winreg.REG_EXPAND_SZ else value)
            if path.is_dir():
                return path
    except OSError:
        pass
    return Path.home() / "Downloads"


def monitor(exe, output, folders):
    api = Windows()
    application = product_metadata(exe)
    system = system_info()
    watcher = ExportWatcher(folders)
    output.mkdir(parents=True)
    log_file = output / "session.jsonl"
    print(f"Log: {log_file}", flush=True)
    print("Use the application normally. Close it to finish the log.", flush=True)
    with log_file.open("x", encoding="utf-8") as log:
        write(log, "session_started", monitor_version=VERSION, system=system, executable=application,
              watch_directories=[str(path) for path in folders], export_extensions=sorted(EXPORT_EXTENSIONS))
        start = time.perf_counter()
        try:
            process = subprocess.Popen([str(exe)], cwd=exe.parent,
                                       creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        except OSError as error:
            write(log, "launch_failed", error=str(error))
            return 1
        write(log, "process_started", pid=process.pid)
        cpu, io = {}, {}
        peak, first_window, unresponsive = None, None, False
        next_sample = next_watch = 0.0
        interrupted = False
        elapsed = 0
        try:
            while True:
                elapsed = round((time.perf_counter() - start) * 1000)
                pids = api.related(process.pid)
                windows = api.windows(pids)
                if windows and first_window is None:
                    first_window = elapsed
                    write(log, "window_opened", elapsed_ms=elapsed)
                hung = any(window[1] for window in windows)
                if hung != unresponsive:
                    unresponsive = hung
                    write(log, "window_unresponsive" if hung else "window_responding", elapsed_ms=elapsed)
                if elapsed >= next_sample or (process.poll() is not None and pids == {process.pid}):
                    rss = api.usage(pids, cpu, io)
                    if rss is not None:
                        peak = max(peak or 0, rss)
                    write(log, "sample", elapsed_ms=elapsed, process_count=len(pids),
                          working_set_bytes=rss, cpu_ms=round(sum(cpu.values()) / 10000, 1),
                          read_bytes=sum(read for read, _ in io.values()) if io else None,
                          write_bytes=sum(written for _, written in io.values()) if io else None)
                    next_sample = elapsed + 1000
                if elapsed >= next_watch:
                    watcher.poll(log, elapsed)
                    next_watch = elapsed + 1000
                if process.poll() is not None and pids == {process.pid}:
                    break
                time.sleep(.05 if first_window is None and elapsed < 30000 else .25)
        except KeyboardInterrupt:
            interrupted = True
        finally:
            watcher.poll(log, elapsed)
            write(log, "monitor_stopped" if interrupted else "session_finished", elapsed_ms=elapsed,
                  exit_code=process.poll(), first_window_ms=first_window,
                  sampled_peak_working_set_bytes=peak, observed_export_files=len(watcher.ids))
    print(f"Send this file: {log_file}", flush=True)
    return 130 if interrupted else int(process.returncode != 0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path, nargs="?")
    parser.add_argument("--watch", action="append", type=Path, default=[],
                        help="Also monitor PDF, PNG and ZPL changes in this folder.")
    parser.add_argument("--output", type=Path, default=Path.home() / "PROJECTZ-Logs")
    options = parser.parse_args()
    if sys.platform != "win32":
        parser.error("This monitor runs on Windows.")
    if options.executable is None:
        try:
            value = input("EXE name or full path: ").strip().strip('"')
        except (EOFError, KeyboardInterrupt):
            return 2
        if not value:
            return 2
        options.executable = Path(value)
    candidate = options.executable
    if not candidate.suffix:
        candidate = candidate.with_suffix(".exe")
    try:
        executable = candidate.resolve(strict=True)
        folders = list(dict.fromkeys(path.resolve() for path in [downloads(), *options.watch] if path.is_dir()))
        for path in options.watch:
            if not path.is_dir():
                raise ValueError(f"Watch folder does not exist: {path}")
        output = options.output.resolve() / now().strftime("%Y%m%d-%H%M%S-%fZ")
        return monitor(executable, output, folders)
    except (OSError, ValueError, struct.error) as error:
        print(str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
