"""Vigilante de cambios con icono en bandeja del sistema.

Detecta modificaciones en las carpetas origen y lanza el backup
tras un periodo de inactividad (debounce). Diseñado para el caso
en que el disco de destino está siempre conectado.
"""

import ctypes
import os
import subprocess
import sys
import threading
import time

try:
    import pystray
    from PIL import Image, ImageDraw
    HAS_TRAY = True
except ImportError:
    HAS_TRAY = False

try:
    from watchdog.observers import Observer
    from watchdog.events import FileSystemEventHandler
    HAS_WATCHDOG = True
except ImportError:
    HAS_WATCHDOG = False

from backup_config import BackupConfig
from constants import APP_DIR, CONFIG_DIR, LOG_FILE, WATCHER_LOCK_FILE
from drive_detector import find_target_drive
from logger_setup import setup_logger

_SKIP_EXTS = {'.tmp', '.lock', '.swp', '.pyc', '.part', '.crdownload'}
_SKIP_PREFIXES = ('~', '.')


class _ChangeHandler(FileSystemEventHandler):
    def __init__(self, on_change):
        super().__init__()
        self._on_change = on_change

    def on_any_event(self, event):
        if event.is_directory:
            return
        name = os.path.basename(getattr(event, 'src_path', ''))
        if not name:
            return
        ext = os.path.splitext(name)[1].lower()
        if ext in _SKIP_EXTS or name.startswith(_SKIP_PREFIXES):
            return
        self._on_change()


def _make_icon(color: str = "green") -> "Image.Image":
    """Genera un icono 64×64 px para la bandeja."""
    palette = {
        "green": (34, 197, 94),
        "blue":  (59, 130, 246),
        "gray":  (120, 120, 120),
        "red":   (239, 68, 68),
    }
    rgb = palette.get(color, (34, 197, 94))
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    # Círculo de fondo
    d.ellipse([2, 2, 62, 62], fill=rgb + (255,))
    # Letra "B" blanca
    d.rectangle([18, 16, 25, 48], fill=(255, 255, 255, 255))
    d.rectangle([18, 16, 38, 24], fill=(255, 255, 255, 255))
    d.rectangle([18, 30, 36, 37], fill=(255, 255, 255, 255))
    d.rectangle([18, 40, 40, 48], fill=(255, 255, 255, 255))
    d.arc([25, 15, 43, 33], start=270, end=90, fill=(255, 255, 255, 255), width=4)
    d.arc([25, 30, 44, 49], start=270, end=90, fill=(255, 255, 255, 255), width=4)
    return img


class BackupWatcher:
    def __init__(self):
        self.logger = setup_logger("backup_watcher")
        self.config = BackupConfig.load()
        self._paused = False
        self._backup_running = False
        self._status = "Iniciando…"
        self._timer: threading.Timer | None = None
        self._lock = threading.Lock()
        self._observer: Observer | None = None
        self._icon: "pystray.Icon | None" = None
        self._drive_was_present: bool | None = None  # None = estado desconocido inicial

    # ------------------------------------------------------------------ #
    # Punto de entrada                                                     #
    # ------------------------------------------------------------------ #

    def run(self):
        if not self._acquire_lock():
            # Ya hay una instancia corriendo; salir silenciosamente.
            sys.exit(0)

        self.logger.info("=== BackupWatcher iniciado ===")

        if not HAS_WATCHDOG:
            self.logger.error("watchdog no instalado. Instala: pip install watchdog")
            self._release_lock()
            sys.exit(1)

        self._start_observer()
        self._start_drive_monitor()

        if HAS_TRAY:
            self._run_with_tray()
        else:
            self.logger.warning("pystray/Pillow no disponible; ejecutando sin bandeja.")
            try:
                while True:
                    time.sleep(60)
            except KeyboardInterrupt:
                pass
            self._shutdown()

    # ------------------------------------------------------------------ #
    # Observer (watchdog)                                                  #
    # ------------------------------------------------------------------ #

    def _start_observer(self):
        self._observer = Observer()
        count = 0
        for src in self.config.sources:
            path = src.get("path", "")
            if os.path.isdir(path):
                self._observer.schedule(_ChangeHandler(self._on_change), path, recursive=True)
                count += 1
                self.logger.info(f"Vigilando: {path}")
            else:
                self.logger.warning(f"Origen no encontrado (se omite): {path}")
        self._observer.start()
        self._set_status(f"Vigilando {count} carpeta(s)")
        self.logger.info(f"Observer iniciado — {count} carpeta(s) vigilada(s)")

    # ------------------------------------------------------------------ #
    # Monitor de reconexión del disco destino                              #
    # ------------------------------------------------------------------ #

    def _start_drive_monitor(self):
        """Hilo que detecta cuando el disco destino se reconecta y lanza backup."""
        def _poll():
            while True:
                time.sleep(20)
                try:
                    present = bool(find_target_drive(self.config))
                    if present and self._drive_was_present is False:
                        # El disco acaba de reconectarse
                        self.logger.info("Disco destino reconectado — lanzando backup de sincronización")
                        self._set_status("Disco reconectado · sincronizando…")
                        if not self._backup_running and not self._paused:
                            threading.Thread(target=self._do_backup, daemon=True).start()
                    self._drive_was_present = present
                except Exception:
                    pass

        t = threading.Thread(target=_poll, daemon=True)
        t.start()

    # ------------------------------------------------------------------ #
    # Lógica de cambio + debounce                                          #
    # ------------------------------------------------------------------ #

    def _on_change(self):
        if self._paused or self._backup_running:
            return
        debounce = getattr(self.config, "watch_debounce_seconds", 30)
        with self._lock:
            if self._timer:
                self._timer.cancel()
            self._timer = threading.Timer(debounce, self._do_backup)
            self._timer.daemon = True
            self._timer.start()
        self._set_status(f"Cambios detectados · backup en {debounce}s…")

    def _do_backup(self):
        self._backup_running = True
        self._set_status("Ejecutando backup…")
        self.logger.info("Lanzando backup por cambios detectados")

        # Recargar config por si cambió mientras el watcher corría
        self.config = BackupConfig.load()

        if not find_target_drive(self.config):
            self.logger.info("Disco destino no conectado — backup pospuesto")
            self._set_status("Disco no conectado · esperando cambios…")
            self._backup_running = False
            return

        try:
            if getattr(sys, "frozen", False):
                exe = os.path.join(os.path.dirname(sys.executable), "BackupEngine.exe")
                cmd = [exe]
            else:
                cmd = [sys.executable, os.path.join(APP_DIR, "backup_engine.py")]

            proc = subprocess.run(
                cmd,
                creationflags=subprocess.CREATE_NO_WINDOW,
                timeout=7200,
            )
            if proc.returncode == 0:
                self._set_status(f"OK · {time.strftime('%H:%M')}")
                self.logger.info("Backup por vigilancia completado")
            elif proc.returncode == 2:
                # Otro backup ya estaba en curso; no es un error
                self._set_status(f"Vigilando {len(self.config.sources)} carpeta(s)")
                self.logger.info("Backup ya en curso, se omite este disparo")
            else:
                self._set_status(f"Errores · {time.strftime('%H:%M')}")
                self.logger.warning(f"Backup terminó con código {proc.returncode}")
        except subprocess.TimeoutExpired:
            self._set_status("Timeout en backup")
            self.logger.error("Timeout esperando al motor de backup")
        except Exception as e:
            self._set_status("Error en backup")
            self.logger.error(f"Error lanzando backup: {e}")
        finally:
            self._backup_running = False

    # ------------------------------------------------------------------ #
    # Bandeja del sistema                                                  #
    # ------------------------------------------------------------------ #

    def _run_with_tray(self):
        from pystray import Icon, Menu, MenuItem as MI

        def toggle_pause(icon, item):
            self._paused = not self._paused
            if self._paused:
                with self._lock:
                    if self._timer:
                        self._timer.cancel()
                        self._timer = None
                self._set_status("Pausado")
                self.logger.info("Vigilancia pausada por el usuario")
            else:
                self._set_status(f"Vigilando {len(self.config.sources)} carpeta(s)")
                self.logger.info("Vigilancia reanudada por el usuario")

        def run_now(icon, item):
            if not self._backup_running:
                threading.Thread(target=self._do_backup, daemon=True).start()

        def show_log_window(icon=None, item=None):
            def _open():
                import tkinter as tk
                from tkinter import scrolledtext

                root = tk.Tk()
                root.title("BackupTool — Logs recientes")
                root.geometry("800x420")
                root.resizable(True, True)

                # Barra superior con estado y botón actualizar
                top = tk.Frame(root)
                top.pack(fill=tk.X, padx=8, pady=(8, 0))
                lbl_status = tk.Label(top, text=f"Estado: {self._status}", anchor="w")
                lbl_status.pack(side=tk.LEFT, fill=tk.X, expand=True)

                txt = scrolledtext.ScrolledText(
                    root, wrap=tk.WORD, font=("Consolas", 9), state=tk.DISABLED
                )
                txt.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)

                def _load():
                    try:
                        with open(LOG_FILE, encoding="utf-8") as f:
                            lines = f.readlines()
                        content = "".join(lines[-80:])
                    except (OSError, FileNotFoundError):
                        content = "(No hay logs disponibles)"
                    txt.config(state=tk.NORMAL)
                    txt.delete("1.0", tk.END)
                    txt.insert(tk.END, content)
                    txt.see(tk.END)
                    txt.config(state=tk.DISABLED)
                    lbl_status.config(text=f"Estado: {self._status}")

                btn_frame = tk.Frame(root)
                btn_frame.pack(fill=tk.X, padx=8, pady=(0, 8))
                tk.Button(btn_frame, text="Actualizar", command=_load).pack(side=tk.LEFT)
                tk.Button(btn_frame, text="Cerrar", command=root.destroy).pack(side=tk.RIGHT)

                _load()
                root.mainloop()

            threading.Thread(target=_open, daemon=True).start()

        def open_log(icon, item):
            try:
                os.startfile(LOG_FILE)
            except Exception:
                pass

        def quit_app(icon, item):
            self.logger.info("Watcher detenido por el usuario")
            icon.stop()

        menu = Menu(
            MI(lambda _: f"Estado: {self._status}", None, enabled=False),
            Menu.SEPARATOR,
            MI("Ver logs recientes", show_log_window, default=True),
            MI("Ejecutar backup ahora", run_now),
            MI(
                lambda _: "Reanudar vigilancia" if self._paused else "Pausar vigilancia",
                toggle_pause,
            ),
            Menu.SEPARATOR,
            MI("Abrir log completo", open_log),
            MI("Salir", quit_app),
        )

        self._icon = Icon(
            "BackupTool",
            _make_icon("green"),
            f"BackupTool · {self._status}",
            menu,
        )
        self._icon.run()   # bloqueante; retorna cuando se llama icon.stop()
        self._shutdown()

    def _set_status(self, msg: str):
        self._status = msg
        if self._icon is None:
            return
        if self._backup_running:
            color = "blue"
        elif self._paused:
            color = "gray"
        elif "Error" in msg or "Timeout" in msg:
            color = "red"
        else:
            color = "green"
        self._icon.icon = _make_icon(color)
        self._icon.title = f"BackupTool · {msg}"

    # ------------------------------------------------------------------ #
    # Apagado limpio                                                       #
    # ------------------------------------------------------------------ #

    def _shutdown(self):
        with self._lock:
            if self._timer:
                self._timer.cancel()
        if self._observer:
            self._observer.stop()
            self._observer.join()
        self._release_lock()
        self.logger.info("=== BackupWatcher detenido ===")

    # ------------------------------------------------------------------ #
    # Lock de instancia única                                              #
    # ------------------------------------------------------------------ #

    def _acquire_lock(self) -> bool:
        os.makedirs(os.path.dirname(WATCHER_LOCK_FILE), exist_ok=True)
        if os.path.exists(WATCHER_LOCK_FILE):
            try:
                with open(WATCHER_LOCK_FILE) as f:
                    pid = int(f.read().strip())
                # Verificar si el proceso sigue vivo (Windows API)
                SYNCHRONIZE = 0x00100000
                handle = ctypes.windll.kernel32.OpenProcess(SYNCHRONIZE, False, pid)
                if handle:
                    ctypes.windll.kernel32.CloseHandle(handle)
                    return False   # proceso vivo → ya hay una instancia
                os.remove(WATCHER_LOCK_FILE)
            except (OSError, ValueError):
                try:
                    os.remove(WATCHER_LOCK_FILE)
                except OSError:
                    pass
        try:
            with open(WATCHER_LOCK_FILE, "x") as f:
                f.write(str(os.getpid()))
            return True
        except FileExistsError:
            return False

    def _release_lock(self):
        try:
            if os.path.exists(WATCHER_LOCK_FILE):
                os.remove(WATCHER_LOCK_FILE)
        except OSError:
            pass


def main():
    BackupWatcher().run()


if __name__ == "__main__":
    main()
