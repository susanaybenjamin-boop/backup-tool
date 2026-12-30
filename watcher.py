"""Vigilante: icono en la bandeja y unico automatismo de copia.

Copia solo los origenes que han cambiado, tras un rato de calma; una vez por hora, al
arrancar y al reconectar el disco hace una pasada completa por si se escapo algo.
"""

import fnmatch
import os
import subprocess
import sys
import threading
import time
from datetime import datetime

import pystray
from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

import permissions
import updater
from backup_config import BackupConfig
from constants import (
    APP_DIR, CONFIG_FILE, EXIT_BUSY, EXIT_NO_DRIVE, EXIT_OK, EXIT_WARNINGS, FROZEN, REOPEN_FLAG,
    STATUS_FILE, UPDATER_TASK_NAME,
)
from drive_detector import find_target_drive
from icon import draw_icon
from logger_setup import setup_logger
from winutil import NO_WINDOW, SingleInstance, is_running, read_json, remove_file

SKIP = ["~*", "*.tmp", "*.lock", "*.swp", "*.pyc", "*.part", "*.crdownload", "*.log"]
MAX_WAIT = 600            # aunque no dejen de llegar cambios, no esperar mas de 10 minutos
FULL_EVERY = 3600
UPDATE_EVERY = 6 * 3600
STALE_DAYS = 3
COLORS = {"ok": "#1f9d63", "busy": "#3b82f6", "paused": "#7b8794", "avisos": "#d98a00",
          "error": "#d64545"}


def program(name):
    """Orden para lanzar otro de los programas, instalado o desde el codigo."""
    if FROZEN:
        return [os.path.join(APP_DIR, name + ".exe")]
    script = {"BackupEngine": "backup_engine.py", "BackupConfig": "config_gui.py",
              "BackupWatcher": "watcher.py"}[name]
    return [sys.executable, os.path.join(APP_DIR, script)]


def make_icon(state):
    state = state if state in COLORS else "ok"
    return draw_icon(64, COLORS[state], state)


class Schedule:
    """Decide cuando toca copiar. Sin hilos ni reloj propio, para poder probarlo."""

    def __init__(self, now, debounce, min_interval):
        self.debounce, self.min_interval = debounce, min_interval
        self.pending = set()
        self.first = self.last = 0
        self.last_end = None
        self.next_full = now + 60

    def change(self, name, now):
        if not self.pending:
            self.first = now
        self.pending.add(name)
        self.last = now

    def due(self, now):
        """None, "full" o el conjunto de origenes que toca copiar."""
        if now >= self.next_full:
            return "full"
        if not self.pending:
            return None
        if self.last_end is not None and now - self.last_end < self.min_interval:
            return None
        if now - self.last >= self.debounce or now - self.first >= MAX_WAIT:
            return set(self.pending)
        return None

    def started(self):
        taken, self.pending = self.pending, set()
        return taken

    def finished(self, now, full, done, taken):
        self.last_end = now
        if not done:
            self.pending |= taken
        if full:
            self.next_full = now + (FULL_EVERY if done else 300)


class ChangeHandler(FileSystemEventHandler):
    def __init__(self, on_change, patterns):
        super().__init__()
        self._on_change = on_change
        self._patterns = [p.lower() for p in SKIP + patterns]

    def on_any_event(self, event):
        if event.event_type not in ("created", "modified", "deleted", "moved"):
            return
        if event.is_directory and event.event_type == "modified":
            return
        paths = [p for p in (event.src_path, getattr(event, "dest_path", "")) if p]
        if any(not self.ignored(p) for p in paths):
            self._on_change()

    def ignored(self, path):
        return any(fnmatch.fnmatchcase(part, p)
                   for part in os.path.normpath(path).lower().split("\\")[1:]
                   for p in self._patterns)


class BackupWatcher:
    def __init__(self):
        self.logger = setup_logger()
        self.config = BackupConfig.load()
        self.config_time = self._config_mtime()
        self.schedule = Schedule(time.monotonic(), 0, 0)
        self.lock = threading.Lock()
        self.observer = None
        self.icon = None
        self.paused = False
        self.running = False
        self.connected = None
        self.last_result = (read_json(STATUS_FILE, {}) or {}).get("result", "ok")
        self.update_at = time.monotonic() + 120
        self.stale_at = time.monotonic() + 600
        self._shown = None

    @staticmethod
    def _config_mtime():
        try:
            return os.path.getmtime(CONFIG_FILE)
        except OSError:
            return 0

    # ----- vigilancia -----

    def apply_config(self):
        self.schedule.debounce = max(5, self.config.watch_debounce_seconds)
        self.schedule.min_interval = max(0, self.config.min_interval_minutes) * 60
        if self.observer:
            self.observer.stop()
            self.observer.join(5)
        self.observer = Observer()
        for source in self.config.sources:
            path, name = source["path"], source["dest"]
            folder = path if os.path.isdir(path) else os.path.dirname(path)
            if not os.path.isdir(folder):
                self.logger.warning(f"No se puede vigilar, no existe: {path}")
                continue
            handler = ChangeHandler(lambda n=name: self.on_change(n), self.config.exclude_patterns)
            try:
                self.observer.schedule(handler, folder, recursive=folder == path)
            except OSError as e:
                self.logger.warning(f"No se puede vigilar {path}: {e}")
        self.observer.start()

    def on_change(self, name):
        if not self.paused:
            with self.lock:
                self.schedule.change(name, time.monotonic())

    # ----- bucle -----

    def loop(self):
        ticks = 0
        while True:
            try:
                self.tick(ticks)
            except Exception as e:
                self.logger.error(f"Error en el vigilante: {e}", exc_info=True)
            ticks += 1
            time.sleep(1)

    def tick(self, ticks):
        now = time.monotonic()
        if ticks % 5 == 0 and self._config_mtime() != self.config_time:
            self.config_time = self._config_mtime()
            self.config = BackupConfig.load()
            if not self.config.auto_start:
                self.logger.info("Copia automatica desactivada en Ajustes; el vigilante se cierra.")
                self.quit()
                return
            self.apply_config()
            self.schedule.next_full = min(self.schedule.next_full, now + 5)
        if ticks % 20 == 0:
            connected = bool(find_target_drive(self.config))
            if connected and self.connected is False:
                self.logger.info("Disco de destino conectado.")
                self.schedule.next_full = now
            self.connected = connected
            self.refresh()
        if now >= self.update_at:
            self.update_at = now + UPDATE_EVERY
            threading.Thread(target=self.auto_update, daemon=True).start()
        if now >= self.stale_at:
            self.stale_at = now + 24 * 3600
            self.warn_if_stale()
        if self.paused or self.running or not self.connected or not self.config.sources:
            return
        with self.lock:
            due = self.schedule.due(now)
        if due:
            self.start_backup(due)

    def start_backup(self, due="full"):
        if self.running:
            return
        self.running = True
        threading.Thread(target=self._backup, args=(due,), daemon=True).start()

    def _backup(self, due):
        full, code = due == "full", None
        with self.lock:
            taken = self.schedule.started()
        self.refresh()
        try:
            cmd = program("BackupEngine")
            for name in [] if full else sorted(due):
                cmd += ["--only", name]
            code = subprocess.run(cmd, creationflags=NO_WINDOW).returncode
        except OSError as e:
            self.logger.error(f"No se pudo lanzar el motor: {e}")
        finally:
            with self.lock:
                done = code not in (None, EXIT_BUSY, EXIT_NO_DRIVE)
                self.schedule.finished(time.monotonic(), full, done, taken)
            self.running = False
        if code not in (EXIT_BUSY, EXIT_NO_DRIVE):
            result = {EXIT_OK: "ok", EXIT_WARNINGS: "avisos"}.get(code, "error")
            result = (read_json(STATUS_FILE, {}) or {}).get("result", result) if code is not None else "error"
            if result == "error" and self.last_result != "error":
                self.notify("La copia ha fallado. Abre BackupTool para ver el motivo.")
            self.last_result = result
        self.refresh()

    def warn_if_stale(self):
        when = (read_json(STATUS_FILE, {}) or {}).get("when")
        if when and (datetime.now() - datetime.fromisoformat(when)).days >= STALE_DAYS:
            self.notify(f"Llevas mas de {STALE_DAYS} dias sin copia de seguridad. Conecta el disco.")

    # ----- actualizaciones -----

    def auto_update(self):
        if not self.config.auto_update or not updater.installed():
            return
        info = updater.check()
        if info.state == "failed":
            self.logger.warning(f"No se pudo comprobar si hay actualizacion: {info.error}")
        if info.state != "new" or updater.recently_tried(info.version):
            return
        if is_running("app"):
            self.update_at = time.monotonic() + 1800  # la aplicacion abierta ya lo ofrece
            return
        self.logger.info(f"Instalando la version {info.version}")
        if not permissions.run_task(UPDATER_TASK_NAME):
            self.logger.warning("Faltan permisos para actualizar; se piden al guardar en la aplicacion.")

    # ----- bandeja -----

    def state(self):
        if self.running:
            return "busy", "Copiando..."
        if self.paused:
            return "paused", "En pausa"
        if not self.connected:
            return "paused", "Disco no conectado"
        return self.last_result, {"ok": "Todo protegido", "avisos": "Copiado con avisos",
                                  "error": "La ultima copia fallo"}.get(self.last_result, "")

    def refresh(self):
        shown = self.state()
        if self.icon and shown != self._shown:
            self._shown = shown
            self.icon.icon = make_icon(shown[0])
            self.icon.title = f"BackupTool - {shown[1]}"
            self.icon.update_menu()

    def notify(self, text):
        try:
            self.icon.notify(text, "BackupTool")
        except Exception as e:
            self.logger.warning(f"No se pudo mostrar el aviso: {e}")

    def open_app(self, *_):
        subprocess.Popen(program("BackupConfig"))

    def toggle_pause(self, *_):
        self.paused = not self.paused
        if not self.paused:
            self.schedule.next_full = time.monotonic()  # recoger lo ocurrido en la pausa
        self.refresh()

    def quit(self, *_):
        if self.icon:
            self.icon.stop()

    def run(self):
        instance = SingleInstance("vigilante")
        if not self.config.auto_start or not instance.acquire():
            return
        self.logger.info("Vigilante iniciado")
        item = pystray.MenuItem
        self.icon = pystray.Icon("BackupTool", make_icon("ok"), "BackupTool", pystray.Menu(
            item(lambda _: self.state()[1], None, enabled=False),
            pystray.Menu.SEPARATOR,
            item("Abrir BackupTool", self.open_app, default=True),
            item("Copiar ahora", lambda *_: self.start_backup()),
            item(lambda _: "Reanudar" if self.paused else "Pausar", self.toggle_pause),
            pystray.Menu.SEPARATOR,
            item("Salir", self.quit)))
        if os.path.exists(REOPEN_FLAG):  # la aplicacion se cerro para actualizarse
            remove_file(REOPEN_FLAG)
            self.open_app()

        def ready(icon):
            icon.visible = True
            self.apply_config()
            self.loop()

        self.icon.run(setup=ready)
        if self.observer:
            self.observer.stop()
        self.logger.info("Vigilante detenido")
        instance.release()
        os._exit(0)  # el hilo del bucle no termina por si solo


if __name__ == "__main__":
    BackupWatcher().run()
