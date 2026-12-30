# -*- mode: python ; coding: utf-8 -*-
import sys
import os

sys.path.insert(0, os.path.abspath('.'))

from PyInstaller.utils.hooks import collect_submodules

hidden_imports = [
    'PyQt6.QtCore',
    'PyQt6.QtGui',
    'PyQt6.QtNetwork',
    'PyQt6.QtWidgets',
    'PIL',
    'PIL.Image',
    'yt_dlp',
    'imageio_ffmpeg',
    'core.config',
    'core.logging_config',
    'core.sound_manager',
    'core.theme_manager',
    'core.updater',
]
hidden_imports += collect_submodules('apps.link_converter')
hidden_imports += collect_submodules('yt_dlp')

datas = [
    ('assets', 'assets'),
]

if os.path.isfile('version.json'):
    datas.append(('version.json', '.'))

a = Analysis(
    ['main.py'],
    pathex=['.'],
    binaries=[],
    datas=datas,
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter', 'core.ui'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='LinkConverter',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon='assets/hub/UnifySuite.ico',
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='LinkConverter',
)

