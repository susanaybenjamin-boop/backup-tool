"""Deteccion de unidades externas usando ctypes (sin dependencias externas)."""

import ctypes
import os
import string

from constants import LAST_BACKUP_FILE


def get_all_drives():
    """Retorna lista de unidades conectadas con letra, etiqueta y tipo."""
    drives = []
    bitmask = ctypes.windll.kernel32.GetLogicalDrives()

    for i, letter in enumerate(string.ascii_uppercase):
        if bitmask & (1 << i):
            drive_letter = f"{letter}:"
            drive_root = f"{letter}:\\"
            drive_type = ctypes.windll.kernel32.GetDriveTypeW(drive_root)
            label = _get_volume_label(drive_root)
            type_name = {
                0: "unknown",
                1: "no_root",
                2: "removable",
                3: "fixed",
                4: "network",
                5: "cdrom",
                6: "ramdisk",
            }.get(drive_type, "unknown")

            drives.append({
                "letter": drive_letter,
                "label": label,
                "type": type_name,
                "type_code": drive_type,
            })
    return drives


def _get_volume_label(drive_root):
    """Obtiene la etiqueta de volumen de una unidad."""
    volume_name = ctypes.create_unicode_buffer(261)
    serial = ctypes.c_ulong()
    max_len = ctypes.c_ulong()
    flags = ctypes.c_ulong()
    fs_name = ctypes.create_unicode_buffer(261)

    result = ctypes.windll.kernel32.GetVolumeInformationW(
        drive_root,
        volume_name, 261,
        ctypes.byref(serial),
        ctypes.byref(max_len),
        ctypes.byref(flags),
        fs_name, 261,
    )
    if result:
        return volume_name.value
    return ""


def find_target_drive(config):
    """
    Busca la unidad destino configurada.
    Prioridad: nombre de volumen > letra de unidad.
    Retorna la letra de unidad (ej: "E:") o None.

    Si hay nombre configurado y no aparece, la letra solo vale cuando ese disco ya
    contiene una copia nuestra: otro USB que coja la misma letra no es el destino.
    """
    drives = get_all_drives()
    name = config.target_volume_name.strip().upper()
    if name:
        for drive in drives:
            if drive["label"].upper() == name and is_drive_ready(drive["letter"]):
                return drive["letter"]

    letter = config.target_drive_letter.strip().upper().rstrip("\\").rstrip(":")
    if letter:
        letter += ":"
        for drive in drives:
            if drive["letter"] == letter and is_drive_ready(letter):
                mark = os.path.join(letter + "\\", config.backup_subfolder, LAST_BACKUP_FILE)
                if not name or os.path.exists(mark):
                    return letter
    return None


def is_drive_ready(drive_letter):
    """Verifica si la unidad esta accesible."""
    drive_path = drive_letter + "\\"
    return os.path.exists(drive_path) and os.access(drive_path, os.R_OK | os.W_OK)
