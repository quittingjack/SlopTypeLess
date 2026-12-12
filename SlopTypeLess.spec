# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for building standalone windowless SlopTypeLess.exe."""

from pathlib import Path
from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH)
ICON_PATH = ROOT / "assets" / "sloptypeless.ico"

hiddenimports = [
    "pystray._win32",
    "PIL._tkinter_finder",
    "PIL.ImageTk",
    "comtypes.stream",
    "comtypes.client",
    "comtypes.gen",
    "sounddevice",
    "_sounddevice_data",
]
hiddenimports += collect_submodules("comtypes.gen")

a = Analysis(
    [str(ROOT / "run.pyw")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "matplotlib",
        "scipy",
        "pandas",
        "pytest",
        "google",
        "pydantic",
        "pydantic_core",
    ],
    noarchive=False,
    optimize=1,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="SlopTypeLess",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,  # Windowless background executable (no black console window)
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ICON_PATH) if ICON_PATH.exists() else None,
)
