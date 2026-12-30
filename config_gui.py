"""Aplicacion BackupTool: estado, carpetas, restauracion, actividad y ajustes."""

import gc
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
import winreg
from datetime import datetime, timedelta
from tkinter import filedialog, messagebox

import customtkinter as ctk

import permissions
import ui_kit as ui
import updater
from backup_config import BackupConfig
from constants import (
    APP_DIR, LOG_FILE, PROGRESS_FILE, REOPEN_FLAG, RUNS_FILE, STATUS_FILE,
    UPDATER_TASK_NAME, WATCHER_TASK_NAME,
)
from drive_detector import find_target_drive, get_all_drives
from history import HistoryStore, parse_stamp, restore_file
from logger_setup import setup_logger
from version import APP_VERSION
from winutil import (
    NO_WINDOW, SingleInstance, fmt_bytes, is_running, long_path, read_json, remove_file, write_json,
)

PAGES = [("home", "Inicio"), ("folder", "Carpetas"), ("restore", "Restaurar"),
         ("activity", "Actividad"), ("settings", "Ajustes")]
WIDE = 940           # por debajo de este ancho logico el diseno pasa a una columna
MONTHS = "ene feb mar abr may jun jul ago sep oct nov dic".split()


def program(name):
    if getattr(sys, "frozen", False):
        return [os.path.join(APP_DIR, name + ".exe")]
    script = {"BackupEngine": "backup_engine.py", "BackupWatcher": "watcher.py"}[name]
    return [sys.executable, os.path.join(APP_DIR, script)]


def nice_date(d):
    today = datetime.now().date()
    day = {0: "hoy", 1: "ayer"}.get((today - d.date()).days,
                                    f"{d.day} {MONTHS[d.month - 1]}" + ("" if d.year == today.year else f" {d.year}"))
    return f"{day}, {d:%H:%M}"


def ago(when):
    try:
        s = (datetime.now() - datetime.fromisoformat(when)).total_seconds()
    except (TypeError, ValueError):
        return "nunca"
    if s < 90:
        return "hace un momento"
    for unit, size in (("día", 86400), ("hora", 3600), ("minuto", 60)):
        if s >= size:
            n = int(s // size)
            return f"hace {n} {unit}{'s' if n != 1 else ''}"


def plural(n, one, many):
    return f"{n:,}".replace(",", ".") + " " + (one if n == 1 else many)


def summarize(status):
    """(titulo, cuando, [(carpeta, que ha pasado, estado)], [carpetas sin cambios]) de la ultima copia."""
    try:
        end = datetime.fromisoformat(status["when"])
    except (KeyError, TypeError, ValueError):
        return "Todavía no hay ninguna copia", "", [], []
    seconds = status.get("seconds") or 0
    start = end - timedelta(seconds=seconds + 2)
    rows, same, worst = [], [], "error" if status.get("message") else "ok"
    for r in status.get("sources", []):
        # Tras una copia parcial, las demas carpetas conservan un resultado anterior
        if datetime.fromisoformat(r["when"]) < start:
            continue
        parts = [plural(r[k], one, one + "s") for k, one in (
            ("new", "nuevo"), ("changed", "modificado"), ("deleted", "borrado")) if r[k]]
        if parts and r["bytes"]:
            parts.append(f"{fmt_bytes(r['bytes'])} copiados")
        if r["problem_count"]:
            parts.append(plural(r["problem_count"], "archivo sin copiar", "archivos sin copiar"))
        if r["failed"]:
            parts.append(r["failed"])
        if ["ok", "avisos", "error"].index(r["result"]) > ["ok", "avisos", "error"].index(worst):
            worst = r["result"]
        if parts:
            rows.append((r["name"], " · ".join(parts), r["result"]))
        else:
            same.append(r["name"])
    took = plural(max(1, round(seconds)), "segundo", "segundos") if seconds < 90 else \
        plural(round(seconds / 60), "minuto", "minutos")
    return CopyStatus.RESULTS[worst], f"{nice_date(end).capitalize()} · duró {took}", rows, same


def user_folder(name, default):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
            return os.path.expandvars(winreg.QueryValueEx(k, name)[0])
    except OSError:
        return os.path.join(os.path.expanduser("~"), default)


def tail(path, lines=400):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 120_000))
            return "\n".join(f.read().decode("utf-8", "replace").splitlines()[1:][-lines:])
    except OSError:
        return ""


class App(ui.AdaptiveWindow):
    def __init__(self):
        gc.disable()  # la hace _collect
        self.config_data = BackupConfig.load()
        ctk.set_appearance_mode(self.config_data.appearance)
        super().__init__(fg_color=ui.BG)
        self.title("BackupTool")
        self.icon_file = ico = os.path.join(getattr(sys, "_MEIPASS", APP_DIR), "app.ico")
        if os.path.exists(ico):
            self.iconbitmap(ico)
        self.logger = setup_logger()
        self.jobs = queue.Queue()
        self.wide = None
        self.page = None
        self.drive = None
        self.usage = None
        self.history_size = 0
        self.granted = True
        self._granted_at = 0
        self._reporting = False
        self.update_info = None
        self.engine = None
        self._status_seen = self._log_seen = self._home_sig = None
        self._dirty = False

        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(1, weight=1)
        self._build_sidebar()
        self.banner = ctk.CTkFrame(self, fg_color=ui.SOFT, corner_radius=0)
        self.holder = ctk.CTkFrame(self, fg_color=ui.BG, corner_radius=0)
        self.holder.grid(row=1, column=1, sticky="nsew")
        self.holder.grid_rowconfigure(0, weight=1)
        self.holder.grid_columnconfigure(0, weight=1)
        self._build_savebar()
        self.pages = {"home": HomePage(self), "folder": FoldersPage(self),
                      "restore": RestorePage(self), "activity": ActivityPage(self),
                      "settings": SettingsPage(self)}
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.show("home")
        self.on_layout(self.winfo_width() / self.scale)
        self.reveal()
        self.after(100, self._drain)
        self.after(200, self._poll)
        self.after(1000, self._collect)
        self.background(self._read_environment, self._environment_ready)
        self.after(1500, self.check_updates)

    # ----- estructura -----

    def _build_sidebar(self):
        self.side = ctk.CTkFrame(self, fg_color=ui.SIDE, corner_radius=0, width=200)
        self.side.grid(row=0, column=0, rowspan=3, sticky="ns")
        self.side.pack_propagate(False)
        self.brand = ctk.CTkLabel(self.side, text="BackupTool", font=ui.font(18, "bold"),
                                  text_color="#ffffff", anchor="w")
        self.brand.pack(fill="x", padx=20, pady=(22, 18))
        self.nav = {}
        for key, text in PAGES:
            b = ctk.CTkButton(self.side, text=text, image=ui.icon(key, ui.SIDE_TEXT), anchor="w",
                              height=42, corner_radius=8, fg_color="transparent",
                              hover_color=ui.SIDE_ON, text_color=ui.SIDE_TEXT, font=ui.font(14),
                              command=lambda k=key: self.show(k))
            b.pack(fill="x", padx=10, pady=2)
            self.nav[key] = b
        self.version_label = ctk.CTkLabel(self.side, text=f"Versión {APP_VERSION}",
                                          font=ui.font(12), text_color=ui.SIDE_TEXT)
        self.version_label.pack(side="bottom", pady=14)
        self.copying = CopyStatus(self.side, self.copy_status_clicked)

    def _build_savebar(self):
        self.savebar = ctk.CTkFrame(self, fg_color=ui.CARD, corner_radius=0, border_width=1,
                                    border_color=ui.LINE)
        ui.label(self.savebar, "Hay cambios sin guardar", weight="bold", wrap=False).pack(
            side="left", padx=20, pady=12)
        ui.button(self.savebar, "Guardar", self.save, "primary", width=110).pack(side="right", padx=(8, 20))
        ui.button(self.savebar, "Descartar", self.discard).pack(side="right")

    def on_layout(self, width):
        wide = width >= WIDE
        if wide != self.wide and hasattr(self, "pages"):
            self.wide = wide
            self.side.configure(width=200 if wide else 62)
            self.brand.configure(text="BackupTool" if wide else "")
            self.version_label.configure(text=f"Versión {APP_VERSION}" if wide else APP_VERSION)
            self.copying.layout(wide)
            for key, text in PAGES:
                self.nav[key].configure(text=text if wide else "", anchor="w" if wide else "center")
            for page in self.pages.values():
                page.layout(wide)
        if hasattr(self, "pages"):
            for page in self.pages.values():
                page.rescaled()

    def show(self, key):
        for k, b in self.nav.items():
            b.configure(fg_color=ui.SIDE_ON if k == key else "transparent")
        if self.page:
            self.pages[self.page].grid_forget()
        self.page = key
        self.pages[key].grid(row=0, column=0, sticky="nsew")
        self.pages[key].opened()

    # ----- trabajo en segundo plano -----

    def background(self, work, done=None):
        """Ejecuta 'work' en un hilo y entrega el resultado a 'done' en el de la ventana."""
        def run():
            try:
                result = work()
            except Exception as e:
                self.logger.error(f"Error en segundo plano: {e}", exc_info=True)
                return
            if done:
                self.jobs.put((done, result))
        threading.Thread(target=run, daemon=True).start()

    def _drain(self):
        try:
            while True:
                done, result = self.jobs.get_nowait()
                done(result)
        except queue.Empty:
            pass
        finally:
            self.after(100, self._drain)

    def _collect(self):
        """Limpieza de memoria, siempre desde la ventana.

        Python la hace en el hilo que toque. Si es uno secundario y encuentra restos de tkinter,
        espera a la ventana, y si la ventana espera a ese hilo se quedan colgados los dos.
        """
        young, _, old = gc.get_count()
        if old > 10:
            gc.collect()
        elif young > 700:
            gc.collect(1)
        self.after(1000, self._collect)

    def _read_environment(self):
        started = time.monotonic()
        drive = find_target_drive(self.config_data)
        usage = shutil.disk_usage(drive + "\\") if drive else None
        size = 0
        if drive:
            store = HistoryStore(self.backup_root(drive))
            size = store.total_size()
            store.close()
        granted = not permissions.can_request() or permissions.granted()
        return drive, usage, size, granted, started

    def _environment_ready(self, result):
        first = self.drive is None and self._home_sig is None
        self.drive, self.usage, self.history_size, granted, started = result
        if started > self._granted_at:  # si no, se leyo antes de conceder el permiso
            self.granted = granted
        self._home_sig = None
        self.refresh_banner()
        if first:
            self.ensure_watcher()
        self.after(8000, lambda: self.background(self._read_environment, self._environment_ready))

    def backup_root(self, drive=None):
        drive = drive or self.drive
        return os.path.join(drive + "\\", self.config_data.backup_subfolder) if drive else None

    def _poll(self):
        progress = read_json(PROGRESS_FILE) if is_running("motor") else None
        status = read_json(STATUS_FILE, {}) or {}
        self.pages["home"].update_state(status, progress)
        self.copying.update_state(status, progress)
        try:
            log_time = os.path.getmtime(LOG_FILE)
        except OSError:
            log_time = 0
        if self.page == "activity" and log_time != self._log_seen:
            self._log_seen = log_time
            self.pages["activity"].reload()
        self.after(700, self._poll)

    def copy_status_clicked(self):
        if self.copying.state == "busy":
            self.show("home")
        else:
            self.show_summary(read_json(STATUS_FILE, {}) or {})

    def show_summary(self, status):
        """Que ha hecho la ultima copia, carpeta a carpeta."""
        head, meta, rows, same = summarize(status)
        d = ui.Dialog(self, "Resumen de la copia", 480)
        d.text(head, 17, "bold")
        d.text(meta, color=ui.MUTED)
        if status.get("message"):
            d.text(status["message"], color=ui.BAD)
        for name, text, state in rows[:10]:
            d.text(name, 13, "bold").pack_configure(pady=0)
            d.text(text, color=ui.MUTED if state == "ok" else ui.STATE_COLOR[state])
        if len(rows) > 10:
            d.text(f"Y {plural(len(rows) - 10, 'carpeta más', 'carpetas más')}.", color=ui.MUTED)
        if same:
            d.text("Sin cambios: " + ", ".join(same) + ".", color=ui.MUTED)
        d.add_button("Cerrar", None, "primary")
        d.add_button("Ver actividad", "activity")
        if d.show():
            self.show("activity")

    def report_callback_exception(self, *error):
        """Sin consola, Tk se calla los errores y el boton parece no hacer nada."""
        self.logger.error("Error en la ventana", exc_info=error)
        if self._reporting:
            return
        self._reporting = True
        try:
            messagebox.showerror("BackupTool", f"Algo ha fallado: {error[1]}\n\n"
                                               "El detalle está en Actividad, en el registro.", parent=self)
        finally:
            self._reporting = False

    # ----- configuracion -----

    def mark_dirty(self, *_):
        if not self._dirty:
            self._dirty = True
            self.savebar.grid(row=2, column=1, sticky="ew")

    def _clean(self):
        self._dirty = False
        self.savebar.grid_forget()

    def discard(self):
        self.config_data = BackupConfig.load()
        ctk.set_appearance_mode(self.config_data.appearance)
        for page in self.pages.values():
            page.load()
        self._clean()

    def save(self):
        try:
            for page in self.pages.values():
                page.store()
        except ValueError as e:
            ui.message(self, "Revisa los ajustes", str(e))
            return False
        self.config_data.save()
        self._clean()
        self._home_sig = None
        self.logger.info("Configuracion guardada.")
        if self.needs_permission() and self.config_data.ask_permissions:
            self.ask_permission()
        self.ensure_watcher()
        return True

    def needs_permission(self):
        wanted = self.config_data.auto_start or self.config_data.auto_update
        return wanted and permissions.can_request() and not self.granted

    def ask_permission(self):
        d = ui.Dialog(self, "Permiso de Windows")
        d.text("Un permiso, una sola vez", 17, "bold")
        d.text("Windows te pedirá confirmar que BackupTool puede:")
        d.text("•  Arrancar al iniciar sesión para copiar tus cambios.\n"
               "•  Instalar sus propias actualizaciones.")
        d.text("Si aceptas, no volverá a pedírtelo. Si no, podrás hacer copias, pero solo "
               "a mano o con el programa abierto.", color=ui.MUTED)
        never = tk.BooleanVar(value=False)
        ctk.CTkCheckBox(d.body, text="No volver a preguntar", variable=never, font=ui.font(),
                        text_color=ui.TEXT, fg_color=ui.ACCENT).pack(anchor="w", pady=(0, 6))
        d.add_button("Dar permiso", True, "primary")
        d.add_button("Ahora no", False)
        if not d.show():
            if never.get():
                self.config_data.ask_permissions = False
                self.config_data.save()
            return False
        result = permissions.request(self.winfo_id())
        self.granted = result == "ok"
        self._granted_at = time.monotonic()
        self.refresh_banner()
        if result == "denied":
            ui.message(self, "Permiso no concedido",
                       "Has cancelado el aviso de Windows. Puedes darlo cuando quieras con el botón "
                       "«Dar permiso».")
        if result == "error":
            ui.message(self, "No se pudo completar",
                       "Windows no ha registrado los permisos. El motivo está en "
                       f"{os.path.join(APP_DIR, 'updates', 'update.log')}")
        return self.granted

    def ensure_watcher(self):
        if self._dirty or not self.config_data.auto_start or not self.config_data.sources:
            return
        if not getattr(sys, "frozen", False) or is_running("vigilante"):
            return
        if not (self.granted and permissions.run_task(WATCHER_TASK_NAME)):
            subprocess.Popen(program("BackupWatcher"))

    # ----- copia -----

    def backup_now(self):
        if self._dirty and not self.save():
            return
        errors = self.config_data.validate()
        if errors:
            ui.message(self, "Falta configurar la copia", "\n".join(errors))
            self.show("folder")
            return
        if not find_target_drive(self.config_data):
            ui.message(self, "Conecta el disco",
                       f"No encuentro el disco «{self.config_data.target_volume_name or self.config_data.target_drive_letter}».")
            return
        self.engine = subprocess.Popen(program("BackupEngine"), creationflags=NO_WINDOW)

    # ----- actualizaciones -----

    def check_updates(self, manual=False):
        def done(info):
            self.update_info = info
            self.pages["settings"].show_update(info)
            self.refresh_banner()
            if not manual:
                return
            if info.state == "new":
                self.offer_update()
            elif info.state == "current":
                ui.message(self, "Estás al día", f"La versión {APP_VERSION} es la última.")
            else:
                ui.message(self, "No se pudo comprobar",
                           f"No sé si hay una versión nueva porque la consulta ha fallado.\n\n{info.error}")
        self.background(updater.check, done)

    def refresh_banner(self):
        for w in self.banner.winfo_children():
            w.destroy()
        if self.update_info and self.update_info.state == "new":
            text = f"Hay una versión nueva: {self.update_info.version}"
            action = ("Actualizar", self.offer_update)
        elif self.needs_permission():
            text = "Falta el permiso de Windows para copiar y actualizar automáticamente."
            action = ("Dar permiso", self.ask_permission)
        else:
            self.banner.grid_forget()
            return
        ui.button(self.banner, action[0], action[1], "primary").pack(side="right", padx=20, pady=8)
        ui.label(self.banner, text, weight="bold").pack(side="left", fill="x", expand=True, padx=20)
        self.banner.grid(row=0, column=1, sticky="ew")

    def offer_update(self):
        info = self.update_info
        if not updater.installed():
            ui.message(self, "Solo en la versión instalada", "Este programa se está ejecutando desde el código.")
            return
        d = ui.Dialog(self, "Actualizar", 520)
        d.text(f"BackupTool {info.version}", 17, "bold")
        d.text(f"Tienes la {APP_VERSION}. El programa se cerrará y volverá a abrirse solo.")
        if info.notes.strip():
            box = ctk.CTkTextbox(d.body, height=170, width=520, font=ui.font(12), fg_color=ui.BG,
                                 text_color=ui.TEXT, wrap="word")
            box.insert("1.0", info.notes.strip())
            box.configure(state="disabled")
            box.pack(fill="x", pady=(0, 8))
        d.add_button("Actualizar", True, "primary")
        d.add_button("Más tarde", False)
        if d.show() and (self.granted or self.ask_permission()):
            self.run_update(info)

    def run_update(self, info):
        started = time.time() - 2
        write_json(REOPEN_FLAG, {})
        if not permissions.run_task(UPDATER_TASK_NAME):
            remove_file(REOPEN_FLAG)
            ui.message(self, "No se pudo actualizar", "Windows no ha dejado arrancar el actualizador.")
            return
        d = ui.Dialog(self, "Actualizando")
        d.protocol("WM_DELETE_WINDOW", lambda: None)
        d.unbind("<Escape>")
        d.text(f"Instalando la versión {info.version}", 17, "bold")
        line = d.text("Preparando…", color=ui.MUTED)
        bar = ctk.CTkProgressBar(d.body, width=460, progress_color=ui.ACCENT)
        bar.set(0)
        bar.pack(fill="x", pady=(0, 12))
        d.show(wait=False)

        def follow():
            s = updater.status()
            state = s.get("state") if s.get("time", 0) >= started else None
            if state == "downloading":
                bar.set(s["done"] / max(1, s["total"]))
                line.configure(text=f"Descargando {fmt_bytes(s['done'])} de {fmt_bytes(s['total'])}")
            elif state == "waiting":
                line.configure(text=s.get("message", ""))
            elif state == "installing":
                bar.set(1)
                line.configure(text="Instalando. El programa se abrirá solo al terminar.")
            elif state is not None or time.time() - started > 60:
                d.close(None)
                remove_file(REOPEN_FLAG)
                ui.message(self, "No se pudo actualizar",
                           s.get("message") if state else "El actualizador no responde.")
                return
            self.after(500, follow)
        follow()

    def close(self):
        if self._dirty:
            d = ui.Dialog(self, "Cambios sin guardar")
            d.text("¿Guardar los cambios antes de salir?", 17, "bold")
            d.add_button("Guardar", "save", "primary")
            d.add_button("No guardar", "drop")
            d.add_button("Cancelar", None)
            answer = d.show()
            if answer is None or (answer == "save" and not self.save()):
                return
        self._save()
        self.destroy()


class CopyStatus(ctk.CTkFrame):
    """Copia en curso, en el menu lateral: se ve desde cualquier pagina. Al acabar abre el resumen."""

    RESULTS = {"ok": "Copia terminada", "avisos": "Terminada, con avisos", "error": "La copia ha fallado"}
    SHOW_RESULT = 12  # segundos

    def __init__(self, side, on_click):
        super().__init__(side, fg_color=ui.SIDE_ON, corner_radius=8)
        self.icon = ctk.CTkLabel(self, text="", height=22)
        self.head = ctk.CTkLabel(self, text="", anchor="w", height=20, font=ui.font(13, "bold"),
                                 text_color="#ffffff")
        self.line = ctk.CTkLabel(self, text="", anchor="w", height=18, font=ui.font(11),
                                 text_color=ui.SIDE_TEXT)
        self.bar = ctk.CTkProgressBar(self, height=5, width=20, progress_color="#4cc38a",
                                      fg_color=ui.SIDE)
        self.wide, self.state, self.until = True, None, 0
        for w in (self, self.icon, self.head, self.line, self.bar):
            w.bind("<Button-1>", lambda e: on_click())
            w.configure(cursor="hand2")

    def layout(self, wide):
        self.wide = wide
        for w in (self.icon, self.head, self.line, self.bar):
            w.pack_forget()
        if wide:
            self.head.pack(fill="x", padx=12, pady=(8, 0))
            self.line.pack(fill="x", padx=12)
        else:
            self.icon.pack(pady=(8, 2))
        self.bar.pack(fill="x", padx=12 if wide else 7, pady=(4, 10))
        if self.state:
            self.pack_configure(padx=10 if wide else 6)

    def update_state(self, status, progress):
        now = time.monotonic()
        if progress:
            total, done = progress.get("total") or 0, progress.get("done") or 0
            self._show("busy", "Copiando…", progress["source"])
            self.bar.set(done / total if total else 0)
            self.until = now + self.SHOW_RESULT
        elif self.state and now < self.until:
            result = status.get("result", "ok")
            self._show(result, self.RESULTS.get(result, ""), "Pulsa para ver el resumen")
            self.bar.set(1)
        elif self.state:
            self.state = None
            self.pack_forget()

    def _show(self, state, head, line):
        if self.line.cget("text") != line:
            self.line.configure(text=line)
        if state == self.state:
            return
        if not self.state:
            self.pack(side="bottom", fill="x", padx=10 if self.wide else 6)
        self.state = state
        self.head.configure(text=head)
        self.icon.configure(image=ui.icon(state, "#ffffff", 18))


class PageBase:
    """Lo que la ventana espera de cada pagina; cada una redefine lo que necesita."""

    def layout(self, wide): ...
    def rescaled(self): ...
    def opened(self): ...
    def load(self): ...
    def store(self): ...


class HomePage(ui.ScrollPage, PageBase):
    TITLES = {"ok": "Todo protegido", "avisos": "Copiado, con avisos",
              "error": "La copia necesita atención", "none": "Todavía no hay ninguna copia"}

    def __init__(self, app):
        super().__init__(app.holder)
        self.app = app
        self.top = ctk.CTkFrame(self, fg_color="transparent")
        self.top.grid(row=0, column=0, sticky="ew", padx=24, pady=(24, 0))
        self.hero = ui.card(self.top)
        self.hero.grid_columnconfigure(1, weight=1)
        self.badge = ctk.CTkLabel(self.hero, text="", width=52)
        self.badge.grid(row=0, column=0, rowspan=2, padx=(20, 14), pady=(20, 0))
        self.title = ui.label(self.hero, "", 24, "bold")
        self.title.grid(row=0, column=1, sticky="ew", pady=(20, 0), padx=(0, 20))
        self.detail = ui.label(self.hero, "", color=ui.MUTED)
        self.detail.grid(row=1, column=1, sticky="ew", padx=(0, 20))
        self.bar = ctk.CTkProgressBar(self.hero, progress_color=ui.INFO, fg_color=ui.SOFT)
        self.go = ui.button(self.hero, "Hacer copia ahora", app.backup_now, "primary", height=40, width=190)
        self.go.grid(row=3, column=0, columnspan=2, sticky="w", padx=20, pady=(16, 20))

        self.disk = ui.card(self.top, "Disco de copias")
        self.disk_name = ui.label(self.disk, "Buscando…", weight="bold")
        self.disk_name.pack(fill="x", padx=18)
        self.disk_bar = ctk.CTkProgressBar(self.disk, progress_color=ui.ACCENT, fg_color=ui.SOFT)
        self.disk_bar.set(0)
        self.disk_bar.pack(fill="x", padx=18, pady=10)
        self.disk_text = ui.label(self.disk, "", color=ui.MUTED)
        self.disk_text.pack(fill="x", padx=18, pady=(0, 6))
        ui.button(self.disk, "Abrir la copia", self.open_copy).pack(anchor="w", padx=18, pady=(4, 18))

        self.list = ui.card(self, "Tus carpetas")
        self.list.grid(row=1, column=0, sticky="ew", padx=24, pady=(16, 24))
        self.rows = ctk.CTkFrame(self.list, fg_color="transparent")
        self.rows.pack(fill="x", padx=18, pady=(0, 14))

    def layout(self, wide):
        self.top.grid_columnconfigure(0, weight=3 if wide else 1, uniform="t" if wide else "")
        self.top.grid_columnconfigure(1, weight=2 if wide else 0, uniform="t" if wide else "")
        self.hero.grid(row=0, column=0, sticky="nsew")
        if wide:
            self.disk.grid(row=0, column=1, sticky="nsew", padx=(16, 0), pady=0)
        else:
            self.disk.grid(row=1, column=0, sticky="nsew", padx=0, pady=(16, 0))

    def open_copy(self):
        root = self.app.backup_root()
        if root and os.path.isdir(root):
            os.startfile(root)
        else:
            ui.message(self.app, "Conecta el disco", "El disco de copias no está conectado.")

    def update_state(self, status, progress):
        app = self.app
        if progress:
            total, done = progress.get("total") or 0, progress.get("done") or 0
            self.title.configure(text="Copiando…")
            text = f"{progress['phase']} · {progress['source']}"
            if progress["phase"] == "Comparando":
                text += f" · {plural(done, 'archivo revisado', 'archivos revisados')}"
            else:
                text += f" · {done} de {total}"
            self.detail.configure(text=text)
            self.bar.grid(row=2, column=0, columnspan=2, sticky="ew", padx=20, pady=(14, 0))
            self.bar.set(done / total if total else 0)
            ui.enable_button(self.go, False)
            if self.badge_state != "busy":
                self.set_badge("busy")
            app._home_sig = None
            # abierta a mitad de una copia: el disco y las carpetas se ven igual
            seen = (status.get("when"), app.drive, len(app.config_data.sources))
            if seen != self.busy_sig:
                self.busy_sig = seen
                self.show_disk()
                self.show_rows(status)
            return
        self.busy_sig = None
        sig = (status.get("when"), app.drive, app.usage and app.usage.free, app.history_size,
               len(app.config_data.sources), ago(status.get("when")))
        if sig == app._home_sig:
            return
        app._home_sig = sig
        self.bar.grid_forget()
        ui.enable_button(self.go, True, "primary")
        result = status.get("result", "none")
        self.set_badge(result)
        self.title.configure(text=self.TITLES[result])
        parts = [status.get("message") or ""]
        if status.get("when"):
            parts.append(f"Última copia {ago(status['when'])}.")
        if app._home_sig[1] is None and app.usage is None:
            parts.append("El disco no está conectado.")
        if not app.config_data.sources:
            parts = ["Elige qué carpetas copiar y en qué disco."]
        self.detail.configure(text=" ".join(p for p in parts if p))
        self.show_disk()
        self.show_rows(status)

    badge_state = busy_sig = None

    def set_badge(self, state):
        self.badge_state = state
        self.badge.configure(image=ui.icon(state, ui.STATE_COLOR[state], 38))

    def show_disk(self):
        app = self.app
        c = app.config_data
        name = c.target_volume_name or c.target_drive_letter or "Sin elegir"
        if not app.usage:
            self.disk_name.configure(text=name)
            self.disk_bar.set(0)
            self.disk_text.configure(text="No conectado")
            return
        self.disk_name.configure(text=f"{name} ({app.drive})")
        self.disk_bar.set(app.usage.used / app.usage.total)
        self.disk_text.configure(text=f"{fmt_bytes(app.usage.free)} libres de {fmt_bytes(app.usage.total)}\n"
                                      f"{fmt_bytes(app.history_size)} en versiones anteriores")

    def show_rows(self, status):
        for w in self.rows.winfo_children():
            w.destroy()
        reports = {s["name"]: s for s in status.get("sources", [])}
        if not self.app.config_data.sources:
            ui.button(self.rows, "Elegir carpetas", lambda: self.app.show("folder"), "primary").pack(anchor="w")
        for source in self.app.config_data.sources:
            r = reports.get(source["dest"])
            row = ctk.CTkFrame(self.rows, fg_color="transparent")
            row.pack(fill="x", pady=5)
            row.grid_columnconfigure(1, weight=1)
            state = r["result"] if r else "none"
            ctk.CTkLabel(row, text="", image=ui.icon(state, ui.STATE_COLOR[state], 16)).grid(
                row=0, column=0, padx=(0, 12))
            ui.label(row, source["dest"], 14, "bold").grid(row=0, column=1, sticky="ew")
            if not r:
                text, color = "Pendiente de la primera copia", ui.MUTED
            elif r["failed"]:
                text, color = r["failed"], ui.BAD
            else:
                text = f"{plural(r['files'], 'archivo', 'archivos')} · {fmt_bytes(r['size'])}"
                color = ui.MUTED
                if r["problem_count"]:
                    text += f" · {plural(r['problem_count'], 'archivo sin copiar', 'archivos sin copiar')}"
                    color = ui.WARN
            ui.label(row, text, color=color).grid(row=1, column=1, sticky="ew")
            if r and (r["problems"] or r["notes"]):
                ui.button(row, "Ver detalles", lambda r=r: self.details(r), height=30).grid(
                    row=0, column=2, rowspan=2, padx=(10, 0))

    def details(self, r):
        d = ui.Dialog(self.app, r["name"], 600)
        d.text(r["name"], 17, "bold")
        for note in r["notes"]:
            d.text(note)
        if r["problems"]:
            d.text(f"{plural(r['problem_count'], 'archivo', 'archivos')} sin copiar. "
                   "Se vuelve a intentar en cada copia.")
            box = ctk.CTkTextbox(d.body, width=600, height=240, font=ui.font(12), fg_color=ui.BG,
                                 text_color=ui.TEXT, wrap="word")
            box.insert("1.0", "\n".join(f"{p['archivo']}\n    {p['motivo']}" for p in r["problems"]))
            box.configure(state="disabled")
            box.pack(fill="both", expand=True)
        d.add_button("Cerrar", True, "primary")
        d.show()


class FoldersPage(ui.ScrollPage, PageBase):
    def __init__(self, app):
        super().__init__(app.holder)
        self.app = app
        self.src = ui.card(self, "Qué se copia")
        self.src.grid(row=0, column=0, sticky="ew", padx=24, pady=(24, 0))
        self.rows = ctk.CTkFrame(self.src, fg_color="transparent")
        self.rows.pack(fill="x", padx=18)
        line = ctk.CTkFrame(self.src, fg_color="transparent")
        line.pack(fill="x", padx=18, pady=(10, 6))
        ui.button(line, "Añadir carpeta", self.add_folder, "primary").pack(side="left")
        ui.button(line, "Añadir archivo", self.add_file).pack(side="left", padx=8)
        self.tips = ctk.CTkFrame(self.src, fg_color="transparent")
        self.tips.pack(fill="x", padx=18, pady=(2, 16))

        dst = ui.card(self, "Dónde se copia")
        dst.grid(row=1, column=0, sticky="ew", padx=24, pady=16)
        ui.label(dst, "Disco", color=ui.MUTED).pack(fill="x", padx=18)
        self.drive_menu = ctk.CTkOptionMenu(
            dst, values=["…"], command=self.pick_drive, height=34, corner_radius=8, width=320,
            font=ui.font(), dropdown_font=ui.font(), fg_color=ui.SOFT, button_color=ui.SOFT,
            button_hover_color=ui.SOFT_HOVER, text_color=ui.TEXT, dynamic_resizing=False)
        self.drive_menu.pack(anchor="w", padx=18, pady=(4, 10))
        ui.label(dst, "Carpeta dentro del disco", color=ui.MUTED).pack(fill="x", padx=18)
        self.sub = tk.StringVar()
        ui.entry(dst, self.sub, 320).pack(anchor="w", padx=18, pady=(4, 18))
        self.load()
        self.sub.trace_add("write", app.mark_dirty)

    def load(self):
        self.sub.set(self.app.config_data.backup_subfolder)
        self.show_rows()
        self.show_drives()

    def opened(self):
        self.show_drives()

    def store(self):
        name = self.sub.get().strip().strip("\\/") or "Backups"
        if any(ch in name for ch in ':*?"<>|') or ".." in name:
            raise ValueError("La carpeta dentro del disco tiene caracteres no válidos.")
        self.app.config_data.backup_subfolder = name

    def show_drives(self):
        c = self.app.config_data
        self.drives = {f"{d['letter']}  {d['label'] or 'Sin nombre'}": d for d in get_all_drives()
                       if d["letter"] != os.environ.get("SystemDrive", "C:") and d["type"] in ("fixed", "removable", "network")}
        current = next((k for k, d in self.drives.items() if c.target_volume_name
                        and d["label"].upper() == c.target_volume_name.upper()), None)
        if not current:
            chosen = c.target_volume_name or c.target_drive_letter
            current = f"{chosen} (no conectado)" if chosen else "Elige un disco"
        self.drive_menu.configure(values=list(self.drives) or ["No hay discos externos conectados"])
        self.drive_menu.set(current)

    def pick_drive(self, key):
        d = self.drives.get(key)
        if d:
            self.app.config_data.target_volume_name = d["label"]
            self.app.config_data.target_drive_letter = d["letter"]
            self.app.mark_dirty()

    def show_rows(self):
        for w in (*self.rows.winfo_children(), *self.tips.winfo_children()):
            w.destroy()
        sources = self.app.config_data.sources
        if not sources:
            ui.label(self.rows, "Aún no has elegido nada.", color=ui.MUTED).pack(fill="x")
        for s in sources:
            row = ctk.CTkFrame(self.rows, fg_color="transparent")
            row.pack(fill="x", pady=4)
            row.grid_columnconfigure(1, weight=1)
            kind = "folder" if s.get("recursive", True) else "file"
            ctk.CTkLabel(row, text="", image=ui.icon(kind, ui.ACCENT)).grid(row=0, column=0, padx=(0, 12))
            missing = not os.path.exists(s["path"])
            ui.label(row, s["path"] + ("  (no se encuentra)" if missing else ""), 14,
                     color=ui.BAD if missing else ui.TEXT).grid(row=0, column=1, sticky="ew")
            ui.button(row, "Quitar", lambda s=s: self.remove(s), "danger", height=30).grid(row=0, column=2)
        have = [os.path.normpath(s["path"]).lower() for s in sources]
        for name, folder in (("Imágenes", user_folder("My Pictures", "Pictures")),
                             ("Vídeos", user_folder("My Video", "Videos")),
                             ("Música", user_folder("My Music", "Music"))):
            low = os.path.normpath(folder).lower()
            if sources and os.path.isdir(folder) and not any(low == h or low.startswith(h + "\\") for h in have):
                row = ctk.CTkFrame(self.tips, fg_color="transparent")
                row.pack(fill="x", pady=2)
                ui.button(row, "Añadir", lambda f=folder: self.add(f), height=28).pack(side="right")
                ui.label(row, f"{name} no se está copiando.", color=ui.MUTED).pack(side="left", fill="x", expand=True)

    def add(self, path):
        if not path:
            return
        c = self.app.config_data
        drive = find_target_drive(c)
        if drive and os.path.normpath(path).lower().startswith(drive.lower()):
            ui.message(self.app, "Ese es el disco de copias", "Elige una carpeta que esté en otro disco.")
            return
        why = c.add_source(path)
        if why:
            ui.message(self.app, "No hace falta añadirla", why)
            return
        self.show_rows()
        self.app.mark_dirty()

    def add_folder(self):
        self.add(filedialog.askdirectory(parent=self.app, title="Carpeta que quieres copiar"))

    def add_file(self):
        self.add(filedialog.askopenfilename(parent=self.app, title="Archivo que quieres copiar"))

    def remove(self, source):
        if ui.confirm(self.app, f"¿Dejar de copiar {source['dest']}?",
                      "Lo que ya está copiado se queda en el disco, pero no se actualizará más.", "Dejar de copiar"):
            self.app.config_data.sources.remove(source)
            self.show_rows()
            self.app.mark_dirty()


class RestorePage(ctk.CTkFrame, PageBase):
    LIMIT = 300

    def __init__(self, app):
        super().__init__(app.holder, fg_color=ui.BG, corner_radius=0)
        self.app, self.token, self.found, self.saved = app, 0, {}, {}
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.grid(row=0, column=0, columnspan=2, sticky="ew", padx=24, pady=(24, 12))
        ui.label(head, "Recuperar un archivo", 20, "bold").pack(fill="x")
        ui.label(head, "Busca por nombre. Aparecen los archivos de la copia y los que borraste o modificaste.",
                 color=ui.MUTED).pack(fill="x", pady=(2, 10))
        line = ctk.CTkFrame(head, fg_color="transparent")
        line.pack(fill="x")
        self.text = tk.StringVar()
        ui.button(line, "Buscar", self.search, "primary", width=100).pack(side="right", padx=(8, 0))
        box = ui.entry(line, self.text)
        box.pack(side="left", fill="x", expand=True)
        box.bind("<Return>", lambda e: self.search())
        self.info = ui.label(head, "", color=ui.MUTED)
        self.info.pack(fill="x", pady=(8, 0))

        self.left = ui.card(self, "Archivos")
        self.files = ui.Table(self.left, [("n", "Nombre", 220, True), ("w", "Ubicación", 260, True)],
                              self.pick, height=4)
        self.files.pack(fill="both", expand=True, padx=14, pady=(0, 14))
        self.right = ui.card(self, "Versiones")
        foot = ctk.CTkFrame(self.right, fg_color="transparent")
        foot.pack(side="bottom", fill="x", padx=14, pady=(0, 14))
        self.actions = [ui.button(foot, "Restaurar", self.restore, "primary"),
                        ui.button(foot, "Guardar en…", self.save_as), ui.button(foot, "Abrir", self.open)]
        for b in self.actions:
            b.pack(side="left", padx=(0, 8))
        self.versions = ui.Table(self.right, [("d", "Fecha", 130, True), ("s", "Tamaño", 80, False),
                                              ("r", "Qué es", 150, True)], self.enable, height=4)
        self.versions.pack(fill="both", expand=True, padx=14, pady=(0, 10))
        self.enable(None)
        self.app_root = None

    def layout(self, wide):
        for i in (0, 1):
            self.grid_columnconfigure(i, weight=0, uniform="")
        for i in (1, 2):
            self.grid_rowconfigure(i, weight=0)
        self.grid_columnconfigure(0, weight=3, uniform="c" if wide else "")
        self.grid_rowconfigure(1, weight=1)
        self.left.grid(row=1, column=0, columnspan=1 if wide else 2, sticky="nsew",
                       padx=(24, 8 if wide else 24), pady=(0, 24 if wide else 8))
        if wide:
            self.grid_columnconfigure(1, weight=2, uniform="c")
            self.right.grid(row=1, column=1, columnspan=1, sticky="nsew", padx=(8, 24), pady=(0, 24))
        else:
            self.grid_rowconfigure(2, weight=1)
            self.right.grid(row=2, column=0, columnspan=2, sticky="nsew", padx=24, pady=(0, 24))

    def rescaled(self):
        self.files.restyle()
        self.versions.restyle()

    def enable(self, chosen):
        for i, b in enumerate(self.actions):
            ui.enable_button(b, bool(chosen), "soft" if i else "primary")

    def search(self):
        text, root = self.text.get().strip(), self.app.backup_root()
        if len(text) < 2:
            self.info.configure(text="Escribe al menos dos letras.")
            return
        if not root:
            self.info.configure(text="Conecta el disco de copias para buscar.")
            return
        self.token += 1
        self.root_dir, token = root, self.token
        self.info.configure(text="Buscando…")
        self.found = {}
        self.versions.fill([])
        self.enable(None)

        def work():
            store = HistoryStore(root)
            store.sync_index()
            keys = [(r[0], r[1]) for r in store.search(text, self.LIMIT)]
            store.close()
            self.app.jobs.put((lambda k: self.show(token, k, False), keys))
            seen, low = set(keys), text.lower()
            for source in self.app.config_data.sources:
                base = long_path(os.path.join(root, source["dest"]))
                if os.path.isfile(base) and low in source["dest"].lower() and (source["dest"], "") not in seen:
                    keys.append((source["dest"], ""))
                for folder, dirs, files in os.walk(base):
                    if token != self.token or len(keys) >= self.LIMIT:
                        break
                    for n in files:
                        if low in n.lower():
                            key = (source["dest"], os.path.relpath(os.path.join(folder, n), base))
                            if key not in seen:
                                keys.append(key)
            return keys[:self.LIMIT]
        self.app.background(work, lambda k: self.show(token, k, True))

    def show(self, token, keys, finished):
        if token != self.token:
            return
        chosen = self.found.get(self.files.selected())
        self.found = {str(i): k for i, k in enumerate(keys)}
        self.files.fill([(i, (os.path.basename(rel) or source, os.path.dirname(os.path.join(source, rel)) or source), None)
                         for i, (source, rel) in self.found.items()])
        for i, k in self.found.items():
            if k == chosen:
                self.files.tree.selection_set(i)
        if not finished:
            self.info.configure(text=f"{len(keys)} en versiones anteriores. Buscando en la copia…")
        elif not keys:
            self.info.configure(text="No hay ningún archivo con ese nombre.")
        else:
            more = " Se muestran los primeros; afina la búsqueda." if len(keys) >= self.LIMIT else ""
            self.info.configure(text=plural(len(keys), "archivo encontrado.", "archivos encontrados.") + more)

    def pick(self, iid):
        if iid is None:
            return
        source, rel = self.found[iid]
        rows, self.saved = [], {}
        current = os.path.join(self.root_dir, source, rel) if rel else os.path.join(self.root_dir, source)
        try:
            st = os.stat(long_path(current))
            rows.append(("actual", (nice_date(datetime.fromtimestamp(st.st_mtime)), fmt_bytes(st.st_size),
                                    "Copia actual"), "ok"))
            self.saved["actual"] = current
        except OSError:
            pass
        store = HistoryStore(self.root_dir)
        for stamp, size, mtime, reason in store.versions(source, rel):
            what = "Antes de borrarlo" if reason == "borrado" else "Antes de modificarlo"
            rows.append((stamp, (nice_date(datetime.fromtimestamp(mtime)), fmt_bytes(size),
                                 f"{what} ({nice_date(parse_stamp(stamp))})"), None))
            self.saved[stamp] = store.path_of(stamp, source, rel)
        store.close()
        self.versions.fill(rows)
        if rows:
            self.versions.tree.selection_set(rows[0][0])

    def _chosen(self):
        return self.found[self.files.selected()], self.saved[self.versions.selected()]

    def _restore_to(self, saved, target):
        try:
            kept = restore_file(saved, target)
        except OSError as e:
            ui.message(self.app, "No se pudo restaurar", str(e))
            return
        self.app.logger.info(f"Restaurado {target}")
        extra = f"\n\nEl que había se ha guardado como «{os.path.basename(kept)}»." if kept else ""
        if ui.confirm(self.app, "Archivo restaurado", target + extra, "Abrir carpeta", "Cerrar"):
            subprocess.Popen(f'explorer /select,"{target}"')

    def restore(self):
        (source, rel), saved = self._chosen()
        origin = next((s["path"] for s in self.app.config_data.sources if s["dest"] == source), None)
        if not origin:
            ui.message(self.app, "Esa carpeta ya no se copia", "Usa «Guardar en…» para elegir dónde dejar el archivo.")
            return
        self._restore_to(saved, os.path.join(origin, rel) if rel else origin)

    def save_as(self):
        (source, rel), saved = self._chosen()
        folder = filedialog.askdirectory(parent=self.app, title="Dónde guardarlo")
        if folder:
            self._restore_to(saved, os.path.join(os.path.normpath(folder), os.path.basename(rel) or source))

    def open(self):
        """Abre un duplicado: si se edita, no se altera la copia de seguridad."""
        import tempfile
        (source, rel), saved = self._chosen()
        target = os.path.join(tempfile.mkdtemp(prefix="backuptool-"), os.path.basename(rel) or source)
        try:
            shutil.copy2(long_path(saved), target)
            os.startfile(target)
        except OSError as e:
            ui.message(self.app, "No se pudo abrir", str(e))


class ActivityPage(ctk.CTkFrame, PageBase):
    def __init__(self, app):
        super().__init__(app.holder, fg_color=ui.BG, corner_radius=0)
        self.app = app
        self.read_once = False
        self.left = ui.card(self, "Copias con cambios")
        self.runs = ui.Table(self.left, [("w", "Cuándo", 130, True), ("r", "Resultado", 90, False),
                                         ("c", "Cambios", 210, True)], height=3)
        self.runs.pack(fill="both", expand=True, padx=14, pady=(0, 14))
        self.right = ui.card(self)
        head = ctk.CTkFrame(self.right, fg_color="transparent")
        head.pack(fill="x", padx=18, pady=(12, 6))
        ui.button(head, "Abrir archivo", self.open_log, height=30).pack(side="right")
        ui.label(head, "Registro", 15, "bold").pack(side="left", fill="x", expand=True)
        self.log = ctk.CTkTextbox(self.right, height=80, font=ctk.CTkFont("Consolas", 12), wrap="word",
                                  fg_color=ui.BG, text_color=ui.TEXT, corner_radius=8)
        self.log.pack(fill="both", expand=True, padx=14, pady=(0, 14))
        self.log.tag_config("bad", foreground="#d65a5a")
        self.log.tag_config("warn", foreground="#c98216")
        self.log.configure(state="disabled")

    def layout(self, wide):
        for i in (0, 1):
            self.grid_columnconfigure(i, weight=0, uniform="")
            self.grid_rowconfigure(i, weight=0)
        self.grid_columnconfigure(0, weight=1, uniform="c" if wide else "")
        if wide:
            self.grid_columnconfigure(1, weight=1, uniform="c")
            self.grid_rowconfigure(0, weight=1)
            self.left.grid(row=0, column=0, sticky="nsew", padx=(24, 8), pady=24)
            self.right.grid(row=0, column=1, sticky="nsew", padx=(8, 24), pady=24)
        else:
            self.grid_rowconfigure(0, weight=2)
            self.grid_rowconfigure(1, weight=3)
            self.left.grid(row=0, column=0, sticky="nsew", padx=24, pady=(24, 8))
            self.right.grid(row=1, column=0, sticky="nsew", padx=24, pady=(8, 24))

    def rescaled(self):
        self.runs.restyle()

    def opened(self):
        self.reload()

    def open_log(self):
        if os.path.exists(LOG_FILE):
            os.startfile(LOG_FILE)

    def reload(self):
        at_end = not self.read_once or self.log.yview()[1] > 0.98
        self.read_once = True
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        for line in tail(LOG_FILE).splitlines():
            tag = "bad" if "| ERROR" in line else "warn" if "| WARNING" in line else ()
            self.log.insert("end", line + "\n", tag)
        if at_end:
            self.log.see("end")
        self.log.configure(state="disabled")
        rows = []
        for i, line in enumerate(reversed(tail(RUNS_FILE, 200).splitlines())):
            try:
                r = json.loads(line)
            except ValueError:
                continue
            parts = [f"{r[k]} {t if r[k] == 1 else t + 's'}" for k, t in (
                ("new", "nuevo"), ("changed", "modificado"), ("deleted", "borrado")) if r[k]]
            if r["problem_count"]:
                parts.append(f"{r['problem_count']} sin copiar")
            if r["failed"]:
                parts.append("falló " + ", ".join(r["failed"]))
            name = {"ok": "Correcta", "avisos": "Con avisos", "error": "Error"}[r["result"]]
            rows.append((str(i), (nice_date(datetime.fromisoformat(r["when"])), name,
                                  r["message"] or ", ".join(parts)), r["result"]))
        self.runs.fill(rows)


class SettingsPage(ui.ScrollPage, PageBase):
    NUMBERS = {"watch_debounce_seconds": (5, 600, "Los segundos de calma"),
               "min_interval_minutes": (0, 1440, "El tiempo entre copias"),
               "history_days": (1, 3650, "Los días de historial"),
               "history_max_gb": (1, 10000, "El tope del historial"),
               "max_backups": (1, 100, "El número de copias completas")}
    THEMES = {"Como Windows": "system", "Claro": "light", "Oscuro": "dark"}
    TYPES = {"Solo cambios": "incremental", "Completa cada vez": "full"}

    def __init__(self, app):
        super().__init__(app.holder)
        self.app = app
        self.vars = {k: tk.StringVar() for k in self.NUMBERS}
        self.flags = {k: tk.BooleanVar() for k in ("auto_start", "history_enabled", "auto_update")}
        self.exclude = tk.StringVar()

        c = self.add_card("Copia automática")
        self.flag(c, "auto_start", "Copiar automáticamente cuando cambie algo")
        self.number(c, "watch_debounce_seconds", "Esperar a que pasen", "segundos sin cambios")
        self.number(c, "min_interval_minutes", "Dejar al menos", "minutos entre copias")

        c = self.add_card("Versiones anteriores")
        self.flag(c, "history_enabled", "Guardar lo que borro o modifico")
        self.number(c, "history_days", "Conservarlo durante", "días")
        self.number(c, "history_max_gb", "Sin pasar de", "GB (se borra antes lo más antiguo)")

        c = self.add_card("Tipo de copia")
        self.kind = self.choice(c, self.TYPES)
        self.number(c, "max_backups", "En copia completa, conservar", "copias")

        c = self.add_card("No copiar")
        ui.label(c, "Nombres de archivos o carpetas, separados por comas. Ejemplo: *.tmp, node_modules",
                 color=ui.MUTED).pack(fill="x", padx=18)
        ui.entry(c, self.exclude).pack(fill="x", padx=18, pady=(6, 18))

        c = self.add_card("Actualizaciones")
        self.version_text = ui.label(c, f"Versión {APP_VERSION}", color=ui.MUTED)
        self.version_text.pack(fill="x", padx=18, pady=(0, 6))
        self.flag(c, "auto_update", "Instalar las versiones nuevas automáticamente")
        ui.button(c, "Buscar actualizaciones", lambda: app.check_updates(True)).pack(
            anchor="w", padx=18, pady=(8, 18))

        c = self.add_card("Aspecto")
        self.theme = self.choice(c, self.THEMES, lambda v: ctk.set_appearance_mode(self.THEMES[v]))
        self.load()
        for v in (*self.vars.values(), *self.flags.values(), self.exclude):
            v.trace_add("write", app.mark_dirty)

    def add_card(self, title):
        c = ui.card(self, title)
        n = len(self.grid_slaves())
        c.grid(row=n, column=0, sticky="ew", padx=24, pady=(24 if n == 0 else 0, 16))
        return c

    def flag(self, c, key, text):
        ui.switch(c, text, self.flags[key]).pack(anchor="w", padx=18, pady=(0, 10))

    def number(self, c, key, before, after):
        line = ctk.CTkFrame(c, fg_color="transparent")
        line.pack(fill="x", padx=18, pady=(0, 14))
        ui.label(line, before, wrap=False).pack(side="left")
        ui.entry(line, self.vars[key], 64, justify="center").pack(side="left", padx=8)
        ui.label(line, after, wrap=False).pack(side="left")

    def choice(self, c, options, command=None):
        def changed(value):
            if command:
                command(value)
            self.app.mark_dirty()
        w = ctk.CTkSegmentedButton(c, values=list(options), command=changed, font=ui.font(), height=34,
                                   selected_color=ui.CHOSEN, selected_hover_color=ui.CHOSEN,
                                   fg_color=ui.SOFT, unselected_color=ui.SOFT, corner_radius=8,
                                   unselected_hover_color=ui.SOFT_HOVER, text_color=ui.TEXT)
        w.pack(anchor="w", padx=18, pady=(2, 16))
        return w

    def load(self):
        c = self.app.config_data
        for k, v in self.vars.items():
            v.set(str(getattr(c, k)))
        for k, v in self.flags.items():
            v.set(bool(getattr(c, k)))
        self.exclude.set(", ".join(c.exclude_patterns))
        self.kind.set(next(k for k, v in self.TYPES.items() if v == c.backup_type))
        self.theme.set(next((k for k, v in self.THEMES.items() if v == c.appearance), "Como Windows"))

    def store(self):
        c, values = self.app.config_data, {}
        for k, (low, high, name) in self.NUMBERS.items():
            text = self.vars[k].get().strip()
            if not text.isdigit() or not low <= int(text) <= high:
                raise ValueError(f"{name}: escribe un número entre {low} y {high}.")
            values[k] = int(text)
        for k, v in values.items():
            setattr(c, k, v)
        for k, v in self.flags.items():
            setattr(c, k, v.get())
        c.exclude_patterns = [p.strip() for p in self.exclude.get().split(",") if p.strip()]
        c.backup_type = self.TYPES[self.kind.get()]
        c.appearance = self.THEMES[self.theme.get()]

    def show_update(self, info):
        text = {"new": f"Versión {APP_VERSION}. Disponible la {info.version}.",
                "current": f"Versión {APP_VERSION}. Es la última.",
                "failed": f"Versión {APP_VERSION}. No se pudo comprobar si hay otra más nueva."}
        self.version_text.configure(text=text[info.state])


def main():
    instance = SingleInstance("app")
    if not instance.acquire():
        import ctypes
        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, "BackupTool")
        if hwnd:
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, 9)
            user32.SetForegroundWindow(hwnd)
        return
    App().mainloop()


if __name__ == "__main__":
    main()
