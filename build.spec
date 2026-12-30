# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec para generar BackupConfig.exe y BackupEngine.exe

import os

block_cipher = None
project_dir = SPECPATH

# ===== BackupEngine (silencioso, ejecutado por Task Scheduler) =====
a_engine = Analysis(
    [os.path.join(project_dir, 'backup_engine.py')],
    pathex=[project_dir],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter', '_tkinter'],
    noarchive=False,
    cipher=block_cipher,
)
pyz_engine = PYZ(a_engine.pure, cipher=block_cipher)
exe_engine = EXE(
    pyz_engine,
    a_engine.scripts,
    [],
    exclude_binaries=True,
    name='BackupEngine',
    debug=False,
    strip=False,
    upx=False,
    console=False,
)

# ===== BackupConfig (GUI tkinter) =====
a_gui = Analysis(
    [os.path.join(project_dir, 'config_gui.py')],
    pathex=[project_dir],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    cipher=block_cipher,
)
pyz_gui = PYZ(a_gui.pure, cipher=block_cipher)
exe_gui = EXE(
    pyz_gui,
    a_gui.scripts,
    [],
    exclude_binaries=True,
    name='BackupConfig',
    debug=False,
    strip=False,
    upx=False,
    console=False,
)

# ===== BackupWatcher (bandeja del sistema + watchdog) =====
a_watcher = Analysis(
    [os.path.join(project_dir, 'watcher.py')],
    pathex=[project_dir],
    binaries=[],
    datas=[],
    hiddenimports=[
        'pystray._win32',
        'watchdog.observers.winapi',
        'PIL._tkinter_finder',
        'tkinter',
        'tkinter.scrolledtext',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    cipher=block_cipher,
)
pyz_watcher = PYZ(a_watcher.pure, cipher=block_cipher)
exe_watcher = EXE(
    pyz_watcher,
    a_watcher.scripts,
    [],
    exclude_binaries=True,
    name='BackupWatcher',
    debug=False,
    strip=False,
    upx=False,
    console=False,
)

# ===== COLLECT: empaqueta los tres .exe en una carpeta compartida =====
coll = COLLECT(
    exe_engine, a_engine.binaries, a_engine.datas,
    exe_gui, a_gui.binaries, a_gui.datas,
    exe_watcher, a_watcher.binaries, a_watcher.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='BackupTool',
)
