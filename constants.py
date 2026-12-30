"""Constantes compartidas para la herramienta de backup."""

import os
import sys

APP_NAME = "BackupTool"

# Directorio de la aplicacion (donde esta el .exe o el script)
if getattr(sys, 'frozen', False):
    APP_DIR = os.path.dirname(sys.executable)
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))

# Config y logs en %APPDATA%\BackupTool (persiste independiente de la instalacion)
DATA_DIR = os.path.join(os.environ.get("APPDATA", APP_DIR), APP_NAME)
CONFIG_DIR = os.path.join(DATA_DIR, "config")
CONFIG_FILE = os.path.join(CONFIG_DIR, "backup_config.json")
LOG_DIR = os.path.join(DATA_DIR, "logs")
LOG_FILE = os.path.join(LOG_DIR, "backup.log")
LOCK_FILE = os.path.join(CONFIG_DIR, ".backup.lock")

TASK_NAME = "BackupTool_AutoBackup"
WATCHER_TASK_NAME = "BackupTool_Watcher"

WATCHER_LOCK_FILE = os.path.join(CONFIG_DIR, ".watcher.lock")

DEFAULT_CONFIG = {
    "sources": [],
    "target_volume_name": "",
    "target_drive_letter": "",
    "backup_type": "incremental",
    "max_backups": 5,
    "exclude_patterns": ["*.tmp", "Thumbs.db", "desktop.ini", "$RECYCLE.BIN"],
    "backup_subfolder": "Backups",
    "watch_debounce_seconds": 30,
    "max_history_snapshots": 5,
}

HISTORY_SUBDIR = "_historial"
