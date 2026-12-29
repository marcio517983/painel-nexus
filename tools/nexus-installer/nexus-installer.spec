# -*- mode: python ; coding: utf-8 -*-
"""Spec do PyInstaller para gerar o .exe do instalador no Windows.

Uso (no Windows, dentro desta pasta):
    python -m pip install -r requirements.txt pyinstaller
    python -m PyInstaller nexus-installer.spec

O executável sai em dist/NexusInstaller.exe (arquivo único, com janela).
"""

a = Analysis(
    ["nexus_installer.py"],
    pathex=[],
    binaries=[],
    datas=[],
    hiddenimports=["serial.tools.list_ports", "esptool"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="NexusInstaller",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
