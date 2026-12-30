"""Modelo de configuracion de backup con persistencia JSON."""

import json
import os
from copy import deepcopy

from constants import CONFIG_DIR, CONFIG_FILE, DEFAULT_CONFIG


class BackupConfig:
    def __init__(self):
        for key, value in DEFAULT_CONFIG.items():
            setattr(self, key, deepcopy(value))

    @classmethod
    def load(cls, path=None):
        """Carga configuracion desde JSON, fusionando con valores por defecto."""
        config = cls()
        filepath = path or CONFIG_FILE
        if os.path.exists(filepath):
            with open(filepath, "r", encoding="utf-8") as f:
                data = json.load(f)
            for key, value in data.items():
                if key in DEFAULT_CONFIG:
                    setattr(config, key, value)
        return config

    def save(self, path=None):
        """Guarda la configuracion actual en JSON."""
        os.makedirs(CONFIG_DIR, exist_ok=True)
        filepath = path or CONFIG_FILE
        data = {}
        for key in DEFAULT_CONFIG:
            data[key] = getattr(self, key)
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

    def to_dict(self):
        return {key: getattr(self, key) for key in DEFAULT_CONFIG}

    def validate(self):
        """Retorna lista de errores de validacion (vacia = valido)."""
        errors = []
        if not self.sources:
            errors.append("No hay carpetas/archivos de origen configurados.")
        for src in self.sources:
            if not os.path.exists(src.get("path", "")):
                errors.append(f"Origen no encontrado: {src.get('path', '???')}")
        if not self.target_volume_name and not self.target_drive_letter:
            errors.append("Debe configurar un nombre de volumen o letra de unidad destino.")
        if self.backup_type not in ("incremental", "full"):
            errors.append(f"Tipo de backup invalido: {self.backup_type}")
        if self.max_backups < 1:
            errors.append("El numero maximo de backups debe ser al menos 1.")
        return errors
