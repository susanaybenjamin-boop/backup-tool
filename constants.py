"""Constantes compartidas para la herramienta de backup."""

import os
import sys

APP_NAME = "BackupTool"
FROZEN = bool(getattr(sys, "frozen", False))

# Directorio de la aplicacion (donde esta el .exe o el script)
if FROZEN:
    APP_DIR = os.path.dirname(sys.executable)
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))

# Config y logs en %APPDATA%\BackupTool (persiste independiente de la instalacion)
DATA_DIR = os.path.join(os.environ.get("APPDATA", APP_DIR), APP_NAME)
CONFIG_DIR = os.path.join(DATA_DIR, "config")
CONFIG_FILE = os.path.join(CONFIG_DIR, "backup_config.json")
LOG_DIR = os.path.join(DATA_DIR, "logs")
LOG_FILE = os.path.join(LOG_DIR, "backup.log")

STATE_DIR = os.path.join(DATA_DIR, "estado")
STATUS_FILE = os.path.join(STATE_DIR, "ultimo.json")       # resultado del ultimo backup
PROGRESS_FILE = os.path.join(STATE_DIR, "progreso.json")   # backup en curso
CHANGES_FILE = os.path.join(STATE_DIR, "cambios.json")     # del vigilante al motor
RUNS_FILE = os.path.join(STATE_DIR, "actividad.jsonl")     # historico de ejecuciones
WINDOW_FILE = os.path.join(STATE_DIR, "ventana.json")
REOPEN_FLAG = os.path.join(STATE_DIR, "reabrir.flag")      # reabrir la app tras actualizar
HISTORY_DB = os.path.join(STATE_DIR, "historial.db")

OLD_TASK_NAME = "BackupTool_AutoBackup"      # tarea de la 1.0 (cada 5 minutos)
WATCHER_TASK_NAME = "BackupTool_Watcher"
UPDATER_TASK_NAME = "BackupTool_Updater"

UPDATE_REPO = "susanaybenjamin-boop/backup-tool"
# Dentro de la instalacion a proposito: ahi solo escribe un administrador, asi que nadie
# puede cambiar el instalador entre que se verifica y se ejecuta.
UPDATE_DIR = os.path.join(APP_DIR, "updates")
UPDATE_STATUS_FILE = os.path.join(UPDATE_DIR, "status.json")

DEFAULT_CONFIG = {
    "config_version": 2,
    "sources": [],
    "target_volume_name": "",
    "target_drive_letter": "",
    "backup_type": "incremental",
    "max_backups": 5,
    "exclude_patterns": ["*.tmp", "Thumbs.db", "desktop.ini", "$RECYCLE.BIN"],
    "backup_subfolder": "Backups",
    "watch_debounce_seconds": 10,
    "min_interval_minutes": 1,
    "history_enabled": True,
    "history_days": 30,
    "history_max_gb": 20,
    "auto_start": True,
    "auto_update": True,
    "ask_permissions": True,
    "appearance": "system",
}

HISTORY_SUBDIR = "_historial"
STAMP_FORMAT = "%Y-%m-%d_%H%M%S"
LAST_BACKUP_FILE = "last_backup.json"

# Codigos de salida de BackupEngine.exe
EXIT_OK, EXIT_ERROR, EXIT_BUSY, EXIT_WARNINGS, EXIT_NO_DRIVE = 0, 1, 2, 3, 4
