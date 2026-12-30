"""Modelo de configuracion de backup con persistencia JSON."""

import os
from copy import deepcopy

from constants import CONFIG_FILE, DEFAULT_CONFIG, HISTORY_SUBDIR, LAST_BACKUP_FILE
from winutil import read_json, write_json


class BackupConfig:
    def __init__(self):
        for key, value in DEFAULT_CONFIG.items():
            setattr(self, key, deepcopy(value))

    @classmethod
    def load(cls, path=None):
        """Carga configuracion desde JSON, fusionando con valores por defecto."""
        config = cls()
        data = read_json(path or CONFIG_FILE, {})
        if not isinstance(data, dict):
            data = {}
        for key, value in data.items():
            if key in DEFAULT_CONFIG:
                setattr(config, key, value)
        # 1.0: "max_history_snapshots = 0" significaba historial apagado
        if "history_enabled" not in data and data.get("max_history_snapshots") == 0:
            config.history_enabled = False
        # Hasta la 2.1.3 se copiaba mas despacio. Quien no toco los tiempos pasa a los nuevos.
        if "config_version" not in data:
            for key, before in (("watch_debounce_seconds", 30), ("min_interval_minutes", 5)):
                if data.get(key) == before:
                    setattr(config, key, DEFAULT_CONFIG[key])
        config.assign_destinations()
        return config

    def save(self, path=None):
        write_json(path or CONFIG_FILE, self.to_dict())

    def to_dict(self):
        return {key: getattr(self, key) for key in DEFAULT_CONFIG}

    def assign_destinations(self):
        """Da a cada origen un nombre propio en la copia.

        Dos carpetas llamadas igual (D:\\Fotos y E:\\Fotos) compartian destino en la 1.0 y
        cada una borraba lo de la otra. El nombre se guarda, asi no cambia al reordenar.
        """
        used = {HISTORY_SUBDIR.lower(), LAST_BACKUP_FILE.lower()}
        used.update(s["dest"].lower() for s in self.sources if s.get("dest"))
        for source in self.sources:
            if source.get("dest"):
                continue
            path = source.get("path", "").rstrip("\\/")
            base = os.path.basename(path) or path.replace(":", "").replace("\\", "_") or "origen"
            name, n = base, 2
            stem, ext = (base, "") if source.get("recursive", True) else os.path.splitext(base)
            while name.lower() in used:
                name, n = f"{stem} ({n}){ext}", n + 1
            source["dest"] = name
            used.add(name.lower())

    def add_source(self, path):
        """Anade un origen. Retorna None o el motivo por el que no se puede."""
        path = os.path.normpath(path)
        low = path.lower()
        for source in self.sources:
            other = os.path.normpath(source["path"]).lower()
            if low == other:
                return "Esa carpeta ya esta en la lista."
            if low.startswith(other.rstrip("\\") + "\\"):
                return f"Ya se copia dentro de {source['path']}."
        self.sources.append({"path": path, "recursive": os.path.isdir(path)})
        self.assign_destinations()
        return None

    def validate(self):
        """Retorna lista de errores que impiden hacer el backup (vacia = valido).

        Que falte un origen no lo impide: los demas se copian y ese sale como error.
        """
        errors = []
        if not self.sources:
            errors.append("No hay carpetas ni archivos para copiar.")
        if not self.target_volume_name and not self.target_drive_letter:
            errors.append("Falta elegir el disco de destino.")
        if self.backup_type not in ("incremental", "full"):
            errors.append(f"Tipo de backup no valido: {self.backup_type}")
        return errors
