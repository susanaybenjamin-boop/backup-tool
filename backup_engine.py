"""Motor de backup silencioso. Ejecutado por Task Scheduler."""

import ctypes
import ctypes.wintypes
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime

from backup_config import BackupConfig
from constants import CONFIG_DIR, HISTORY_SUBDIR, LOCK_FILE
from drive_detector import find_target_drive, is_drive_ready
from logger_setup import setup_logger


class BackupEngine:
    def __init__(self, config, logger):
        self.config = config
        self.logger = logger
        self._drive_found = False
        self._lock_busy = False

    def run(self):
        """Punto de entrada principal. Retorna True si el backup se completo."""
        self.logger.info("=== Inicio de proceso de backup ===")

        # Detectar unidad destino con reintentos
        drive = self._detect_drive_with_retry(retries=3, delay=5)
        if not drive:
            self.logger.info("Unidad destino no detectada. Saliendo.")
            return False

        # La unidad está presente — marcarla antes del lock para que el GUI
        # pueda distinguir "SSD no conectado" de "backup ya en curso".
        self._drive_found = True

        # Verificar espacio disponible antes de continuar
        if not self._check_space(drive):
            return False

        # Adquirir lock
        if not self._acquire_lock():
            self.logger.warning("Otro proceso de backup en ejecucion. Saliendo.")
            self._lock_busy = True
            return None  # None = lock ocupado (distinto de False = backup fallido)

        try:
            backup_root = os.path.join(drive + "\\", self.config.backup_subfolder)
            os.makedirs(backup_root, exist_ok=True)

            if self.config.backup_type == "full":
                success = self._run_full_backup(backup_root)
            else:
                history_stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
                success = self._run_incremental_backup(backup_root, history_stamp)

            if success:
                self._save_last_backup_info(backup_root)
                self.logger.info("=== Backup completado exitosamente ===")
            else:
                self.logger.error("=== Backup finalizado con errores ===")
            return success

        except Exception as e:
            self.logger.error(f"Error inesperado durante el backup: {e}", exc_info=True)
            return False
        finally:
            self._release_lock()

    def _detect_drive_with_retry(self, retries=3, delay=5):
        """Intenta detectar la unidad con reintentos."""
        for attempt in range(retries):
            drive = find_target_drive(self.config)
            if drive:
                self.logger.info(f"Unidad destino detectada: {drive}")
                return drive
            if attempt < retries - 1:
                self.logger.debug(f"Intento {attempt + 1}/{retries}: unidad no encontrada, reintentando en {delay}s...")
                time.sleep(delay)
        return None

    def _run_incremental_backup(self, backup_root, history_stamp=None):
        """Backup incremental: mirror de cada origen."""
        all_ok = True
        max_hist = getattr(self.config, "max_history_snapshots", 0)

        for source in self.config.sources:
            src_path = source.get("path", "")
            if not os.path.exists(src_path):
                self.logger.warning(f"Origen no encontrado, omitiendo: {src_path}")
                continue

            dest_name = os.path.basename(src_path.rstrip("\\/"))
            if not dest_name:
                dest_name = src_path.replace(":", "").replace("\\", "_")
            dest_path = os.path.join(backup_root, dest_name)

            # Calcular carpeta de historial para este origen
            history_dir = None
            if history_stamp and max_hist > 0:
                history_dir = os.path.join(
                    backup_root, HISTORY_SUBDIR, history_stamp, dest_name
                )

            if os.path.isfile(src_path):
                ok = self._backup_single_file(src_path, backup_root)
            else:
                ok = self._backup_directory(src_path, dest_path, incremental=True,
                                            history_dir=history_dir)
            if not ok:
                all_ok = False

        # Retención del historial
        if max_hist > 0:
            self._enforce_history_retention(
                os.path.join(backup_root, HISTORY_SUBDIR), max_hist
            )

        return all_ok

    def _run_full_backup(self, backup_root):
        """Backup completo: crea carpeta con timestamp."""
        timestamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
        full_backup_dir = os.path.join(backup_root, timestamp)
        os.makedirs(full_backup_dir, exist_ok=True)

        all_ok = True
        for source in self.config.sources:
            src_path = source.get("path", "")
            if not os.path.exists(src_path):
                self.logger.warning(f"Origen no encontrado, omitiendo: {src_path}")
                continue

            dest_name = os.path.basename(src_path.rstrip("\\/"))
            if not dest_name:
                dest_name = src_path.replace(":", "").replace("\\", "_")
            dest_path = os.path.join(full_backup_dir, dest_name)

            if os.path.isfile(src_path):
                ok = self._backup_single_file(src_path, full_backup_dir)
            else:
                ok = self._backup_directory(src_path, dest_path, incremental=False)
            if not ok:
                all_ok = False

        # Aplicar retencion
        self._enforce_retention(backup_root)
        return all_ok

    def _predownload_offline_files(self, src_path):
        """Fuerza la descarga de archivos en la nube (iCloud, OneDrive) antes del backup.
        Abre cada archivo offline para que Windows los descargue localmente."""
        # FILE_ATTRIBUTE_OFFLINE=0x1000, FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS=0x400000
        CLOUD_ATTRS = 0x1000 | 0x400000
        downloaded = 0
        for root, dirs, files in os.walk(src_path):
            dirs[:] = [d for d in dirs if d not in ("$RECYCLE.BIN", "System Volume Information")]
            for filename in files:
                filepath = os.path.join(root, filename)
                try:
                    attrs = getattr(os.stat(filepath), "st_file_attributes", 0)
                    if attrs & CLOUD_ATTRS:
                        # Abrir y leer 1 byte fuerza la descarga completa del archivo
                        with open(filepath, "rb") as f:
                            f.read(1)
                        downloaded += 1
                except (OSError, PermissionError):
                    pass
        if downloaded:
            self.logger.info(f"  Pre-descarga: {downloaded} archivos descargados de la nube")

    def _backup_directory(self, src_path, dest_path, incremental=True, history_dir=None):
        """Respalda un directorio usando robocopy."""
        self.logger.info(f"Respaldando directorio: {src_path} -> {dest_path}")

        # Archivar en historial los archivos que el MIR va a eliminar
        if history_dir and incremental and os.path.exists(dest_path):
            self._archive_deleted_files(src_path, dest_path, history_dir)

        # Forzar descarga de archivos en la nube antes de copiar
        self._predownload_offline_files(src_path)

        # Construir comando robocopy
        cmd = ["robocopy", src_path, dest_path]
        if incremental:
            cmd.extend(["/MIR", "/XO"])  # Mirror + skip archivos sin cambios
        else:
            cmd.append("/MIR")  # Mirror completo

        # /NFL=sin lista archivos, /NDL=sin lista dirs, /NP=sin % progreso, /NJH=sin cabecera
        # Sin /NJS para conservar el resumen final con totales en el log
        cmd.extend(["/R:3", "/W:5", "/NFL", "/NDL", "/NP", "/NJH"])

        # Directorios siempre excluidos: papeleras del sistema y papelera de iCloud
        always_excluded_dirs = ["$RECYCLE.BIN", "System Volume Information", ".Trash"]
        if self.config.exclude_patterns:
            cmd.append("/XF")
            cmd.extend(self.config.exclude_patterns)
        cmd.extend(["/XD"] + always_excluded_dirs)

        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            # Leer linea a linea: el proceso Python permanece activo (CPU visible en el gestor)
            file_count = 0
            output_lines = []
            for line in proc.stdout:
                line = line.strip()
                if line:
                    file_count += 1
                    self.logger.info(f"  robocopy: {line}")
                    if len(output_lines) < 50:
                        output_lines.append(line)
            proc.wait(timeout=7200)

            rc = proc.returncode
            # Codigos robocopy (bitmask): bit0=copiados, bit1=extra, bit2=mismatch, bit3=errores, bit4=fatal
            if rc & 16:
                # Error fatal (bit4): robocopy no pudo copiar nada. Reintentar con Python.
                self.logger.warning(f"  robocopy: error fatal (codigo: {rc}), reintentando con Python...")
                for l in output_lines[:20]:
                    self.logger.warning(f"    {l}")
                return self._backup_directory_python(src_path, dest_path, incremental)
            elif rc & 8:
                # Algunos elementos fallaron (bit3), pero no fatal.
                # bit0 puede estar a 0 si todos los archivos estaban ya al dia (omitidos).
                self.logger.warning(f"  Parcial: algunos elementos no se pudieron copiar (codigo: {rc})")
                return True
            else:
                # rc < 8: exito total (0=sin cambios, 1=copiados, 2=extra, etc.)
                if file_count:
                    self.logger.info(f"  Completado: {file_count} entradas procesadas (codigo: {rc})")
                else:
                    self.logger.info(f"  Completado sin cambios (codigo: {rc})")
                return True
        except subprocess.TimeoutExpired:
            proc.kill()
            self.logger.error(f"  Timeout al respaldar: {src_path}")
            return False
        except FileNotFoundError:
            self.logger.warning("  robocopy no disponible, usando fallback Python")
            return self._backup_directory_python(src_path, dest_path, incremental)

    def _backup_directory_python(self, src_path, dest_path, incremental=True):
        """Fallback: backup usando shutil cuando robocopy no esta disponible."""
        try:
            os.makedirs(dest_path, exist_ok=True)
            copied = 0
            skipped = 0
            deleted = 0

            # Construir el conjunto de rutas relativas presentes en el origen
            src_relpaths = set()
            for root, dirs, files in os.walk(src_path):
                dirs[:] = [d for d in dirs if d not in ("$RECYCLE.BIN", "System Volume Information", ".Trash")]
                rel_root = os.path.relpath(root, src_path)
                src_relpaths.add(rel_root)
                for filename in files:
                    src_relpaths.add(os.path.join(rel_root, filename))

            # Copiar archivos nuevos o modificados
            for root, dirs, files in os.walk(src_path):
                dirs[:] = [d for d in dirs if d not in ("$RECYCLE.BIN", "System Volume Information", ".Trash")]

                rel_path = os.path.relpath(root, src_path)
                dest_dir = os.path.join(dest_path, rel_path)
                os.makedirs(dest_dir, exist_ok=True)

                for filename in files:
                    if any(self._match_pattern(filename, p) for p in self.config.exclude_patterns):
                        continue

                    src_file = os.path.join(root, filename)
                    dst_file = os.path.join(dest_dir, filename)

                    if incremental and os.path.exists(dst_file):
                        if os.path.getmtime(src_file) <= os.path.getmtime(dst_file):
                            skipped += 1
                            continue

                    try:
                        shutil.copy2(src_file, dst_file)
                        copied += 1
                    except (PermissionError, OSError) as e:
                        self.logger.warning(f"  No se pudo copiar {src_file}: {e}")

            # Eliminar del destino lo que ya no existe en el origen (mirror)
            for root, dirs, files in os.walk(dest_path, topdown=False):
                rel_root = os.path.relpath(root, dest_path)
                for filename in files:
                    rel_file = os.path.join(rel_root, filename)
                    if rel_file not in src_relpaths:
                        try:
                            os.remove(os.path.join(root, filename))
                            deleted += 1
                        except OSError as e:
                            self.logger.warning(f"  No se pudo eliminar {rel_file}: {e}")
                # Eliminar subdirectorios vacíos que ya no existen en el origen
                rel_dir = os.path.relpath(root, dest_path)
                if rel_dir != "." and rel_dir not in src_relpaths:
                    try:
                        os.rmdir(root)
                        deleted += 1
                    except OSError:
                        pass  # No vacío todavía, se intentará en iteraciones superiores

            self.logger.info(f"  Python backup: {copied} copiados, {skipped} omitidos, {deleted} eliminados")
            return True
        except Exception as e:
            self.logger.error(f"  Error en backup Python: {e}")
            return False

    def _backup_single_file(self, src_file, dest_dir):
        """Respalda un archivo individual."""
        self.logger.info(f"Respaldando archivo: {src_file}")
        try:
            os.makedirs(dest_dir, exist_ok=True)
            shutil.copy2(src_file, dest_dir)
            self.logger.info(f"  Archivo copiado correctamente")
            return True
        except (PermissionError, OSError) as e:
            self.logger.error(f"  Error al copiar archivo: {e}")
            return False

    def _archive_deleted_files(self, src_path, dest_path, history_dir):
        """Copia al historial los archivos presentes en destino pero ausentes en origen."""
        archived = 0
        for root, dirs, files in os.walk(dest_path):
            dirs[:] = [d for d in dirs if d not in (
                "$RECYCLE.BIN", "System Volume Information", ".Trash", HISTORY_SUBDIR
            )]
            rel_root = os.path.relpath(root, dest_path)
            src_root = os.path.join(src_path, rel_root) if rel_root != "." else src_path
            for filename in files:
                if not os.path.exists(os.path.join(src_root, filename)):
                    dest_file = os.path.join(root, filename)
                    archive_file = (
                        os.path.join(history_dir, rel_root, filename)
                        if rel_root != "."
                        else os.path.join(history_dir, filename)
                    )
                    try:
                        os.makedirs(os.path.dirname(archive_file), exist_ok=True)
                        shutil.copy2(dest_file, archive_file)
                        archived += 1
                    except (OSError, PermissionError) as e:
                        self.logger.warning(f"  No se pudo archivar {dest_file}: {e}")
        if archived:
            self.logger.info(f"  Historial: {archived} archivo(s) guardado(s) antes del sync")

    def _enforce_history_retention(self, history_root, max_snapshots):
        """Elimina snapshots de historial más antiguos que max_snapshots."""
        if not os.path.exists(history_root):
            return
        entries = []
        for name in os.listdir(history_root):
            path = os.path.join(history_root, name)
            if os.path.isdir(path):
                try:
                    datetime.strptime(name, "%Y-%m-%d_%H%M%S")
                    entries.append((name, path))
                except ValueError:
                    continue
        entries.sort(reverse=True)  # Más reciente primero
        for name, path in entries[max_snapshots:]:
            self.logger.info(f"Eliminando snapshot de historial antiguo: {name}")
            try:
                shutil.rmtree(path)
            except OSError as e:
                self.logger.error(f"Error al eliminar historial {path}: {e}")

    def _enforce_retention(self, backup_root):
        """Elimina backups completos antiguos que excedan max_backups."""
        if self.config.backup_type != "full":
            return

        entries = []
        for name in os.listdir(backup_root):
            path = os.path.join(backup_root, name)
            if os.path.isdir(path) and name not in (".", ".."):
                # Solo considerar carpetas con formato de timestamp
                try:
                    datetime.strptime(name, "%Y-%m-%d_%H%M%S")
                    entries.append((name, path))
                except ValueError:
                    continue

        entries.sort(reverse=True)  # Mas reciente primero
        to_delete = entries[self.config.max_backups:]
        for name, path in to_delete:
            self.logger.info(f"Eliminando backup antiguo: {name}")
            try:
                shutil.rmtree(path)
            except OSError as e:
                self.logger.error(f"Error al eliminar {path}: {e}")

    def _save_last_backup_info(self, backup_root):
        """Guarda informacion del ultimo backup exitoso."""
        info = {
            "timestamp": datetime.now().isoformat(),
            "type": self.config.backup_type,
            "sources": [s.get("path", "") for s in self.config.sources],
        }
        info_file = os.path.join(backup_root, "last_backup.json")
        try:
            with open(info_file, "w", encoding="utf-8") as f:
                json.dump(info, f, indent=2, ensure_ascii=False)
        except OSError:
            pass

    # ------------------------------------------------------------------ #
    # Verificación de espacio en disco                                     #
    # ------------------------------------------------------------------ #

    @staticmethod
    def _fmt_bytes(n):
        """Formatea bytes en unidad legible."""
        for unit in ("B", "KB", "MB", "GB", "TB"):
            if abs(n) < 1024.0:
                return f"{n:.1f} {unit}"
            n /= 1024.0
        return f"{n:.1f} PB"

    def _calc_sources_size(self):
        """Calcula el tamaño total de todos los orígenes en bytes."""
        total = 0
        for source in self.config.sources:
            path = source.get("path", "")
            if os.path.isfile(path):
                try:
                    total += os.path.getsize(path)
                except OSError:
                    pass
            elif os.path.isdir(path):
                for root, dirs, files in os.walk(path):
                    dirs[:] = [d for d in dirs if d not in (
                        "$RECYCLE.BIN", "System Volume Information", ".Trash"
                    )]
                    for f in files:
                        try:
                            total += os.path.getsize(os.path.join(root, f))
                        except OSError:
                            pass
        return total

    def _check_space(self, drive):
        """
        Verifica espacio disponible en el destino.
        Retorna True si es seguro continuar, False para abortar.
        """
        MIN_FREE = 200 * 1024 * 1024   # 200 MB: mínimo absoluto
        WARN_FREE = 500 * 1024 * 1024  # 500 MB: advertencia en incremental

        try:
            usage = shutil.disk_usage(drive + "\\")
            free = usage.free
            total = usage.total
        except OSError as e:
            self.logger.warning(f"No se pudo leer espacio en disco: {e}")
            return True  # No bloquear si no podemos leer

        if self.config.backup_type == "full":
            self.logger.info("Calculando tamaño de orígenes para backup completo…")
            src_size = self._calc_sources_size()
            self.logger.info(
                f"Espacio: orígenes={self._fmt_bytes(src_size)} | "
                f"destino libre={self._fmt_bytes(free)} / total={self._fmt_bytes(total)}"
            )
            if free < MIN_FREE:
                self.logger.error(
                    f"Espacio crítico en destino: solo {self._fmt_bytes(free)} disponibles. "
                    "Backup abortado."
                )
                return False
            if free < src_size:
                self.logger.error(
                    f"Espacio insuficiente para backup completo: "
                    f"necesita ~{self._fmt_bytes(src_size)}, disponible {self._fmt_bytes(free)}. "
                    "Backup abortado."
                )
                return False
            self.logger.info(
                f"Espacio suficiente: {self._fmt_bytes(free - src_size)} de margen."
            )
        else:  # incremental
            self.logger.info(
                f"Espacio en destino: libre={self._fmt_bytes(free)} / total={self._fmt_bytes(total)}"
            )
            if free < MIN_FREE:
                self.logger.error(
                    f"Espacio crítico en destino: solo {self._fmt_bytes(free)} disponibles. "
                    "Backup abortado."
                )
                return False
            if free < WARN_FREE:
                self.logger.warning(
                    f"Espacio en destino muy bajo: {self._fmt_bytes(free)} disponibles. "
                    "Continúa con precaución."
                )

        return True

    def _acquire_lock(self):
        """Crea archivo .lock para evitar ejecuciones concurrentes."""
        os.makedirs(CONFIG_DIR, exist_ok=True)

        if os.path.exists(LOCK_FILE):
            try:
                with open(LOCK_FILE) as f:
                    pid = int(f.read().strip())
                # Verificar si el proceso sigue vivo con la API de Windows
                SYNCHRONIZE = 0x00100000
                handle = ctypes.windll.kernel32.OpenProcess(SYNCHRONIZE, False, pid)
                if handle:
                    ctypes.windll.kernel32.CloseHandle(handle)
                    return False  # Proceso vivo → lock válido
                # Proceso muerto → lock huérfano, eliminar
                self.logger.warning(f"Lock huérfano detectado (PID {pid} muerto), eliminando.")
                os.remove(LOCK_FILE)
            except (OSError, ValueError):
                try:
                    os.remove(LOCK_FILE)
                except OSError:
                    pass

        # Apertura atómica: 'x' falla con FileExistsError si el archivo ya existe,
        # evitando la race condition de check-then-create.
        try:
            with open(LOCK_FILE, "x") as f:
                f.write(str(os.getpid()))
            return True
        except FileExistsError:
            return False
        except OSError:
            return False

    def _release_lock(self):
        """Elimina el archivo .lock."""
        try:
            if os.path.exists(LOCK_FILE):
                os.remove(LOCK_FILE)
        except OSError:
            pass

    def _show_completion_dialog(self, success):
        """Muestra un dialogo al usuario para indicar cuando puede desconectar el SSD."""
        try:
            if success:
                msg = "El backup ha finalizado correctamente.\n\nYa puedes desconectar el SSD externo con seguridad."
                title = "Backup Completado"
                icon = 0x40  # MB_ICONINFORMATION
            else:
                msg = "El backup finalizó con errores.\n\nRevisa el log antes de desconectar el SSD."
                title = "Backup con Errores"
                icon = 0x30  # MB_ICONWARNING
            # MB_OK | MB_SETFOREGROUND para que aparezca encima de otras ventanas
            ctypes.windll.user32.MessageBoxW(0, msg, title, icon | 0x1000)
        except Exception:
            pass

    @staticmethod
    def _match_pattern(filename, pattern):
        """Compara un nombre de archivo con un patron simple (*.ext)."""
        if pattern.startswith("*."):
            return filename.lower().endswith(pattern[1:].lower())
        return filename.lower() == pattern.lower()


class ShutdownBlocker:
    """
    Bloquea el apagado/reinicio de Windows mientras el backup está en curso.
    Usa ShutdownBlockReasonCreate (ventana oculta) igual que Windows Update.
    """

    _WM_CLOSE           = 0x0010
    _WM_DESTROY         = 0x0002
    _WM_QUERYENDSESSION = 0x0011
    _WM_ENDSESSION      = 0x0016

    def __init__(self, reason: str = "Copia de seguridad en curso. Se reiniciará al terminar…"):
        self._reason = reason
        self._hwnd: int | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._allow_shutdown = False

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self._ready.wait(timeout=3)

    def stop(self):
        """Libera el bloqueo y deja que Windows proceda con el apagado."""
        self._allow_shutdown = True
        if self._hwnd:
            ctypes.windll.user32.ShutdownBlockReasonDestroy(self._hwnd)
            ctypes.windll.user32.PostMessageW(self._hwnd, self._WM_CLOSE, 0, 0)
        if self._thread:
            self._thread.join(timeout=2)
        self._hwnd = None

    def _run(self):
        wt = ctypes.wintypes
        user32   = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        WNDPROCTYPE = ctypes.WINFUNCTYPE(
            ctypes.c_long, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM,
        )

        _self = self

        def wnd_proc(hwnd, msg, wparam, lparam):
            if msg == _self._WM_QUERYENDSESSION:
                return 0 if not _self._allow_shutdown else 1
            if msg == _self._WM_ENDSESSION:
                if wparam:
                    user32.PostQuitMessage(0)
                return 0
            if msg == _self._WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        wnd_proc_cb = WNDPROCTYPE(wnd_proc)

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [
                ("style",         ctypes.c_uint),
                ("lpfnWndProc",   WNDPROCTYPE),
                ("cbClsExtra",    ctypes.c_int),
                ("cbWndExtra",    ctypes.c_int),
                ("hInstance",     wt.HANDLE),
                ("hIcon",         wt.HANDLE),
                ("hCursor",       wt.HANDLE),
                ("hbrBackground", wt.HANDLE),
                ("lpszMenuName",  wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR),
            ]

        hInstance  = kernel32.GetModuleHandleW(None)
        class_name = "BackupToolShutdownBlocker"

        wc = WNDCLASSW()
        wc.lpfnWndProc   = wnd_proc_cb
        wc.hInstance     = hInstance
        wc.lpszClassName = class_name
        user32.RegisterClassW(ctypes.byref(wc))

        hwnd = user32.CreateWindowExW(
            0, class_name, "BackupTool",
            0, 0, 0, 0, 0,
            None, None, hInstance, None,
        )

        if hwnd:
            self._hwnd = hwnd
            user32.ShutdownBlockReasonCreate(hwnd, self._reason)

        self._ready.set()

        # Bucle de mensajes de Windows
        class MSG(ctypes.Structure):
            _fields_ = [
                ("hwnd",    wt.HWND),
                ("message", wt.UINT),
                ("wParam",  wt.WPARAM),
                ("lParam",  wt.LPARAM),
                ("time",    wt.DWORD),
                ("pt",      ctypes.c_long * 2),
            ]

        msg = MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        user32.UnregisterClassW(class_name, hInstance)


def main():
    logger = setup_logger(console=False)
    config = BackupConfig.load()

    errors = config.validate()
    if errors:
        for e in errors:
            logger.error(f"Error de configuracion: {e}")
        sys.exit(1)

    engine = BackupEngine(config, logger)

    blocker = ShutdownBlocker()
    blocker.start()
    try:
        success = engine.run()
    finally:
        blocker.stop()

    if success is None:
        sys.exit(2)   # 2 = lock ocupado (otro backup en curso)
    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()
