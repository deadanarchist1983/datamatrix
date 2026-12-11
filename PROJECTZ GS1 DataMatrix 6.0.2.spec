# -*- mode: python ; coding: utf-8 -*-
import os
from pathlib import Path
from PySide6.QtCore import qVersion

root = Path(SPECPATH)
if qVersion() != "6.5.3":
    raise RuntimeError(f"Expected Qt 6.5.3, found {qVersion()}. Install requirements.txt.")
native = root / "native"
libraries = (
    ("PROJECTZ_RUST_LIBRARY", root / "rust/target/release/projectz_gs1.dll"),
    ("PROJECTZ_ZINT_LIBRARY", native / "projectz_zint.dll"),
    ("PROJECTZ_ZXING_LIBRARY", native / "projectz_zxing.dll"),
)
binaries = []
for variable, default in libraries:
    path = Path(os.environ.get(variable) or default)
    if not path.is_file() or path.name != default.name:
        raise FileNotFoundError(f"{variable} must point to {default.name}. See CONTRIBUTING.md.")
    binaries.append((str(path), "native"))

datas = [(str(root / "theme.qss"), ".")]
datas += [(str(license_file), "native") for license_file in (
    native / "ZINT-LICENSE.txt",
    native / "LIBERATION-LICENSE.txt",
    native / "reader/ZXING-LICENSE.txt",
)]

a = Analysis(
    ["app.py"], pathex=[], binaries=binaries, datas=datas, hiddenimports=[],
    hookspath=[], runtime_hooks=[], excludes=["reportlab", "zxingcpp", "numpy", "treepoem", "tkinter", "PIL.ImageTk", "PIL.ImageQt", "PIL.AvifImagePlugin", "PIL._avif"],
    noarchive=False, optimize=0,
)
def keep(entry):
    name = entry[0].lower().replace(chr(92), "/")
    leaf = name.rsplit("/", 1)[-1]
    if leaf == "opengl32sw.dll" or leaf.startswith("_avif."):
        return False
    if "/translations/" in name and leaf.endswith(".qm"):
        return not leaf.startswith("qt_help") and leaf.rsplit("_", 1)[-1][:-3] in {"en", "ru"}
    if "/imageformats/" in name:
        return leaf in {"qico.dll", "qjpeg.dll", "qsvg.dll"}
    return True


a.binaries = [entry for entry in a.binaries if keep(entry)]
a.datas = [entry for entry in a.datas if keep(entry)]
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, a.binaries, a.datas, [], name="PROJECTZ GS1 DataMatrix 6.0.2",
    version="version_info.txt", debug=False, bootloader_ignore_signals=False,
    strip=False, upx=False, console=False,
)
