# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller build definition for the Windows desktop app.

Build it with packaging/build.ps1, or let the GitHub Actions workflow do it.

ffmpeg and Deno are deliberately NOT bundled -- they'd add ~150 MB to the
executable. videoscraper/tools.py fetches them on first run instead.
"""

import os

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))

# yt-dlp loads its extractors dynamically, so PyInstaller can't see them by
# following imports -- without this, every site fails at runtime.
hidden = collect_submodules("yt_dlp")
datas = collect_data_files("yt_dlp")

a = Analysis(
    [os.path.join(ROOT, "main.py")],
    pathex=[ROOT],
    binaries=[],
    datas=datas,
    hiddenimports=hidden,
    hookspath=[],
    runtime_hooks=[],
    excludes=["pytest", "numpy", "PIL"],
    noarchive=False,
)

# PyInstaller 6 folded everything into a.pure; a.zipped_data is deprecated and
# documented as always empty, so passing it here does nothing but earn a warning.
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="VideoScraper",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    # UPX compression is a common false-positive trigger for antivirus, and
    # this executable is already being downloaded by non-technical users.
    upx=False,
    runtime_tmpdir=None,
    console=False,  # no console window -- this is a windowed app
    disable_windowed_traceback=False,
    icon=None,
)
