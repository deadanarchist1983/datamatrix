# -*- mode: python ; coding: utf-8 -*-
a = Analysis(["monitor.py"], pathex=[SPECPATH])
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, a.binaries, a.datas, [], name="PROJECTZ Monitor",
    debug=False, strip=False, upx=False, console=True,
)
