# -*- mode: python ; coding: utf-8 -*-
# PyInstaller: genera los cuatro programas en dist/BackupTool. Usar build.ps1.

import os
import re

from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo)

here = SPECPATH
version = re.search(r'"([\d.]+)"', open(os.path.join(here, 'version.py'), encoding='utf-8').read())[1]
numbers = tuple(([int(n) for n in version.split('.')] + [0, 0, 0, 0])[:4])
ico = os.path.join(here, 'app.ico')
NOT_USED = ['numpy', 'setuptools', 'pkg_resources', 'pytest']


def info(description):
    return VSVersionInfo(
        ffi=FixedFileInfo(filevers=numbers, prodvers=numbers),
        kids=[StringFileInfo([StringTable('0C0A04B0', [
            StringStruct('CompanyName', 'BackupTool'), StringStruct('ProductName', 'BackupTool'),
            StringStruct('FileDescription', description), StringStruct('FileVersion', version),
            StringStruct('ProductVersion', version)])]),
            VarFileInfo([VarStruct('Translation', [0x0C0A, 1200])])])


parts = []
for script, name, description, datas, hidden, excludes in (
    ('backup_engine.py', 'BackupEngine', 'BackupTool - copia de seguridad', [], [],
     ['tkinter', 'PIL', 'customtkinter']),
    ('config_gui.py', 'BackupConfig', 'BackupTool', [(ico, '.')], [], []),
    ('watcher.py', 'BackupWatcher', 'BackupTool - vigilante', [], ['pystray._win32'],
     ['tkinter', 'customtkinter']),
    ('updater.py', 'BackupUpdater', 'BackupTool - permisos y actualizaciones', [], ['permissions'],
     ['tkinter', 'PIL', 'customtkinter']),
):
    a = Analysis([os.path.join(here, script)], pathex=[here], datas=datas, hiddenimports=hidden,
                 excludes=NOT_USED + excludes)
    exe = EXE(PYZ(a.pure), a.scripts, [], exclude_binaries=True, name=name, console=False, upx=False,
              icon=ico, version=info(description))
    parts += [exe, a.binaries, a.datas]

COLLECT(*parts, upx=False, name='BackupTool')
