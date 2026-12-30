"""Utilidades de Windows y de ficheros: rutas largas, borrado robusto, JSON atomico, mutex."""

import ctypes
import json
import os
import shutil
import stat
import tempfile
import time
import zlib

from constants import DATA_DIR

NO_WINDOW = 0x08000000


def long_path(path):
    """Prefijo \\\\?\\ para superar los 260 caracteres (node_modules, .git...)."""
    path = os.path.abspath(path)
    if path.startswith("\\\\?\\"):
        return path
    if path.startswith("\\\\"):
        return "\\\\?\\UNC\\" + path[2:]
    return "\\\\?\\" + path


def _make_writable_and_retry(func, path, exc):
    # Windows no deja borrar archivos de solo lectura (todos los objetos de .git lo son).
    if not isinstance(exc, PermissionError):
        raise exc
    os.chmod(path, stat.S_IWRITE)
    func(path)


def remove_tree(path):
    """Borra una carpeta entera aunque contenga archivos de solo lectura."""
    shutil.rmtree(long_path(path), onexc=_make_writable_and_retry)


def remove_file(path):
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except PermissionError:
        os.chmod(path, stat.S_IWRITE)
        os.remove(path)


def write_json(path, data):
    """Escritura atomica: nunca deja un JSON a medias."""
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        for attempt in range(10):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:  # otro proceso lo esta leyendo ahora mismo
                if attempt == 9:
                    raise
                time.sleep(0.05)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def read_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


class SingleInstance:
    """Exclusion entre procesos con un mutex de Windows.

    Sustituye al archivo .lock con PID: Windows reutiliza los PID, y tras un reinicio un
    .lock viejo podia parecer vivo e impedir el arranque.
    """

    def __init__(self, name):
        tag = zlib.crc32(DATA_DIR.lower().encode("utf-8"))
        self._name = f"Local\\BackupTool_{name}_{tag:08x}"
        self._handle = None

    def acquire(self):
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = kernel32.CreateMutexW(None, False, self._name)
        exists = ctypes.get_last_error() == 183  # ERROR_ALREADY_EXISTS
        if not handle:
            return False
        if exists:
            kernel32.CloseHandle(handle)
            return False
        self._handle = handle
        self._kernel32 = kernel32
        return True

    def release(self):
        if self._handle:
            self._kernel32.CloseHandle(self._handle)
            self._handle = None


def is_running(name):
    """True si otro proceso tiene cogido ese SingleInstance."""
    probe = SingleInstance(name)
    if probe.acquire():
        probe.release()
        return False
    return True


def fmt_bytes(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024.0:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}".replace(".", ",")
        n /= 1024.0
    return f"{n:.1f} PB".replace(".", ",")
