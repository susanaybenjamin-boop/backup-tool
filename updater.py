"""Actualizacion automatica desde GitHub Releases, al estilo de BENJAGEST.

La aplicacion y el vigilante solo PREGUNTAN si hay version nueva. Quien descarga e instala
es la tarea BackupTool_Updater, que corre como SYSTEM: sin aviso de administrador. Descarga
siempre del repositorio fijado en el codigo, comprueba el SHA-256 que publica GitHub y deja
cada paso en updates\\update.log.
"""

import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass

from constants import APP_DIR, FROZEN, UPDATE_DIR, UPDATE_REPO, UPDATE_STATUS_FILE
from version import APP_VERSION
from winutil import NO_WINDOW, read_json, remove_file, write_json

API_URL = f"https://api.github.com/repos/{UPDATE_REPO}/releases/latest"
ASSET_PREFIX = f"https://github.com/{UPDATE_REPO}/releases/download/"
ASSET_RE = re.compile(r"BackupTool_Setup_(\d+(?:\.\d+)+)\.exe")
KEEP_INSTALLERS = 3
RETRY_SAME_VERSION = 24 * 3600


@dataclass
class CheckResult:
    """Tres respuestas distintas: hay version, estas al dia, o no se pudo preguntar."""
    state: str                  # "new" | "current" | "failed"
    version: str = ""
    url: str = ""
    sha256: str = ""
    size: int = 0
    notes: str = ""
    error: str = ""


def version_key(text):
    parts = [int(n) for n in re.findall(r"\d+", text)]
    while parts and parts[-1] == 0:
        parts.pop()
    return parts


def _open(url, timeout):
    request = urllib.request.Request(url, headers={
        "User-Agent": "BackupTool", "Accept": "application/vnd.github+json, application/octet-stream"})
    return urllib.request.urlopen(request, timeout=timeout)


def parse_release(data, current=APP_VERSION):
    version = str(data.get("tag_name", "")).lstrip("vV").strip()
    if not version_key(version):
        return CheckResult("failed", error="Respuesta sin numero de version")
    if version_key(version) <= version_key(current):
        return CheckResult("current", version)
    for asset in data.get("assets", []):
        m = ASSET_RE.fullmatch(asset.get("name", ""))
        if not m or version_key(m[1]) != version_key(version):
            continue
        digest = asset.get("digest") or ""
        url = asset.get("browser_download_url", "")
        if not digest.startswith("sha256:") or not url.startswith(ASSET_PREFIX):
            return CheckResult("failed", version, error="El instalador publicado no se puede verificar")
        return CheckResult("new", version, url, digest[7:].lower(), asset.get("size", 0),
                           data.get("body") or "")
    return CheckResult("failed", version, error=f"La version {version} no trae instalador")


def check():
    try:
        with _open(API_URL, 15) as r:
            return parse_release(json.load(r))
    except Exception as e:  # sin red, sin releases, formato raro: nunca rompe la aplicacion
        return CheckResult("failed", error=f"{type(e).__name__}: {e}")


def installed():
    """Solo actualiza una instalacion de verdad, nunca el codigo en desarrollo."""
    return FROZEN and os.path.exists(os.path.join(APP_DIR, "unins000.exe"))


def status():
    return read_json(UPDATE_STATUS_FILE, {}) or {}


def recently_tried(version):
    """Evita el bucle de reinstalar una version que no llega a quedar puesta."""
    s = status()
    return s.get("version") == version and time.time() - s.get("time", 0) < RETRY_SAME_VERSION


# ---------------------------------------------------------------------- #
# Parte con permisos (tarea BackupTool_Updater)                            #
# ---------------------------------------------------------------------- #

def _set_status(state, version="", done=0, total=0, message=""):
    write_json(UPDATE_STATUS_FILE, {"state": state, "version": version, "done": done,
                                    "total": total, "message": message, "time": time.time()})


def download(info, folder, progress):
    os.makedirs(folder, exist_ok=True)
    target = os.path.join(folder, f"BackupTool_Setup_{info.version}.exe")
    part, digest, done, last = target + ".part", hashlib.sha256(), 0, 0
    with _open(info.url, 60) as r, open(part, "wb") as f:
        while chunk := r.read(1 << 18):
            f.write(chunk)
            digest.update(chunk)
            done += len(chunk)
            if time.monotonic() - last > 0.5:
                last = time.monotonic()
                progress(done, info.size)
    if digest.hexdigest() != info.sha256:
        remove_file(part)
        raise ValueError("El instalador descargado no coincide con el publicado; no se instala")
    os.replace(part, target)
    return target


def prune_installers(folder, keep):
    """Conserva el que se instala y los dos anteriores, por si hay que volver atras."""
    found = [n for n in os.listdir(folder) if ASSET_RE.fullmatch(n)]
    found.sort(key=lambda n: version_key(ASSET_RE.fullmatch(n)[1]), reverse=True)
    others = [n for n in found if n != os.path.basename(keep)]
    for name in others[KEEP_INSTALLERS - 1:]:
        remove_file(os.path.join(folder, name))


def _backup_running():
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq BackupEngine.exe", "/NH"],
                         capture_output=True, creationflags=NO_WINDOW).stdout
    return b"BackupEngine.exe" in out


def run_update(logger):
    if not installed():
        logger.warning("Esto no es una instalacion; no se actualiza.")
        return False
    info = check()
    if info.state != "new":
        logger.info(f"Nada que instalar: {info.state} {info.version} {info.error}")
        _set_status(info.state, info.version, message=info.error)
        return info.state == "current"
    try:
        logger.info(f"Descargando {info.version} desde {info.url}")
        _set_status("downloading", info.version, 0, info.size)
        setup = download(info, UPDATE_DIR,
                         lambda d, t: _set_status("downloading", info.version, d, t))
        prune_installers(UPDATE_DIR, setup)
        logger.info("Instalador descargado y verificado (SHA-256 correcto)")
        for _ in range(360):  # hasta 30 minutos
            if not _backup_running():
                break
            _set_status("waiting", info.version, message="Esperando a que termine la copia en curso")
            time.sleep(5)
        else:
            raise TimeoutError("Hay una copia en curso desde hace 30 minutos; se reintentara")
        _set_status("installing", info.version)
        # El instalador cierra los programas (este tambien) y arranca el vigilante al acabar.
        subprocess.Popen(
            [setup, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/ALLUSERS",
             f"/DIR={APP_DIR}", f"/LOG={os.path.join(UPDATE_DIR, 'install.log')}"],
            cwd=os.environ.get("SystemRoot", "C:\\Windows"), creationflags=0x8 | 0x200)
        logger.info("Instalador lanzado")
        return True
    except Exception as e:
        logger.error(f"La actualizacion ha fallado: {e}", exc_info=True)
        _set_status("failed", info.version, message=str(e))
        return False


def main():
    from logger_setup import setup_logger
    logger = setup_logger("updater", os.path.join(UPDATE_DIR, "update.log"))
    if len(sys.argv) == 3 and sys.argv[1] == "--setup":
        import permissions
        ok = permissions.setup(sys.argv[2], logger)
    elif sys.argv[1:] == ["--update"]:
        ok = run_update(logger)
    else:
        ok = False
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
