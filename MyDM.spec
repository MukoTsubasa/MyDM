# -*- mode: python ; coding: utf-8 -*-
import os
from PyInstaller.utils.hooks import collect_all

version_file = os.path.join('build', 'version_info.txt')
dnd_datas, dnd_binaries, dnd_imports = collect_all('tkinterdnd2')

a = Analysis(
    ['run.py'],
    pathex=['.'],
    binaries=dnd_binaries,
    datas=[('app/icons', 'app/icons')] + dnd_datas,
    hiddenimports=dnd_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='MyDM',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version=version_file if os.path.isfile(version_file) else None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='MyDM',
)
