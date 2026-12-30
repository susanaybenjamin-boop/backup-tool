"""GUI de configuracion para la herramienta de backup."""

import os
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from backup_config import BackupConfig
from backup_engine import BackupEngine
from constants import APP_DIR, LOG_FILE
from drive_detector import find_target_drive, get_all_drives
from logger_setup import setup_logger
from scheduler import TaskSchedulerManager


class BackupConfigGUI:
    def __init__(self, root):
        self.root = root
        self.root.title("Backup Tool - Configuracion")
        self.root.geometry("700x680")
        self.root.resizable(True, True)
        self.root.minsize(600, 580)

        self.config = BackupConfig.load()
        self.logger = setup_logger(console=True)
        self.scheduler = TaskSchedulerManager(self.logger)

        self._apply_style()
        self._build_ui()
        self._load_config_to_ui()
        self._update_scheduler_status()
        self._update_watcher_status()

    def _apply_style(self):
        style = ttk.Style()
        style.theme_use("clam")
        self.root.configure(bg="#f0f0f0")

    def _build_ui(self):
        # --- Notebook con pestanas ---
        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True, padx=10, pady=(10, 5))

        self._build_sources_tab()
        self._build_target_tab()
        self._build_settings_tab()

        # --- Seccion del Scheduler (siempre visible) ---
        self._build_scheduler_section()
        self._build_watcher_section()

        # --- Visor de log ---
        self._build_log_viewer()

    # ========== PESTANA FUENTES ==========
    def _build_sources_tab(self):
        frame = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(frame, text="  Fuentes  ")

        ttk.Label(frame, text="Carpetas y archivos a respaldar:", font=("", 10, "bold")).pack(anchor="w")

        # Lista de fuentes
        list_frame = ttk.Frame(frame)
        list_frame.pack(fill="both", expand=True, pady=(5, 5))

        scrollbar = ttk.Scrollbar(list_frame)
        scrollbar.pack(side="right", fill="y")

        self.sources_listbox = tk.Listbox(
            list_frame, yscrollcommand=scrollbar.set, font=("Consolas", 9), height=10
        )
        self.sources_listbox.pack(fill="both", expand=True)
        scrollbar.config(command=self.sources_listbox.yview)

        # Botones
        btn_frame = ttk.Frame(frame)
        btn_frame.pack(fill="x", pady=(5, 0))

        ttk.Button(btn_frame, text="Agregar Carpeta", command=self._add_folder).pack(side="left", padx=(0, 5))
        ttk.Button(btn_frame, text="Agregar Archivo", command=self._add_file).pack(side="left", padx=(0, 5))
        ttk.Button(btn_frame, text="Eliminar Seleccionado", command=self._remove_source).pack(side="left")

    def _add_folder(self):
        path = filedialog.askdirectory(title="Seleccionar carpeta para respaldar")
        if path:
            path = os.path.normpath(path)
            # Evitar duplicados
            existing = [s.get("path", "") for s in self.config.sources]
            if path not in existing:
                self.config.sources.append({"path": path, "recursive": True})
                self.sources_listbox.insert("end", f"[DIR] {path}")

    def _add_file(self):
        path = filedialog.askopenfilename(title="Seleccionar archivo para respaldar")
        if path:
            path = os.path.normpath(path)
            existing = [s.get("path", "") for s in self.config.sources]
            if path not in existing:
                self.config.sources.append({"path": path, "recursive": False})
                self.sources_listbox.insert("end", f"[FILE] {path}")

    def _remove_source(self):
        selection = self.sources_listbox.curselection()
        if selection:
            idx = selection[0]
            self.sources_listbox.delete(idx)
            if idx < len(self.config.sources):
                del self.config.sources[idx]

    # ========== PESTANA DESTINO ==========
    def _build_target_tab(self):
        frame = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(frame, text="  Destino  ")

        ttk.Label(frame, text="Configuracion de unidad destino:", font=("", 10, "bold")).pack(anchor="w", pady=(0, 10))

        # Nombre de volumen
        vol_frame = ttk.LabelFrame(frame, text="Nombre de Volumen (prioritario)", padding=10)
        vol_frame.pack(fill="x", pady=(0, 10))

        vol_row = ttk.Frame(vol_frame)
        vol_row.pack(fill="x")

        self.volume_name_var = tk.StringVar()
        ttk.Label(vol_row, text="Nombre:").pack(side="left")
        ttk.Entry(vol_row, textvariable=self.volume_name_var, width=30).pack(side="left", padx=5)
        ttk.Button(vol_row, text="Detectar Unidades", command=self._detect_drives).pack(side="left")

        # Lista de unidades detectadas
        self.drives_listbox = tk.Listbox(vol_frame, font=("Consolas", 9), height=4)
        self.drives_listbox.pack(fill="x", pady=(5, 0))
        self.drives_listbox.bind("<<ListboxSelect>>", self._on_drive_select)

        # Letra de unidad (fallback)
        letter_frame = ttk.LabelFrame(frame, text="Letra de Unidad (fallback)", padding=10)
        letter_frame.pack(fill="x", pady=(0, 10))

        letter_row = ttk.Frame(letter_frame)
        letter_row.pack(fill="x")

        self.drive_letter_var = tk.StringVar()
        ttk.Label(letter_row, text="Letra:").pack(side="left")
        ttk.Entry(letter_row, textvariable=self.drive_letter_var, width=10).pack(side="left", padx=5)
        ttk.Label(letter_row, text="(ej: E:)", foreground="gray").pack(side="left")

        # Subcarpeta de backup
        sub_frame = ttk.LabelFrame(frame, text="Carpeta de Backup en el SSD", padding=10)
        sub_frame.pack(fill="x")

        sub_row = ttk.Frame(sub_frame)
        sub_row.pack(fill="x")

        self.subfolder_var = tk.StringVar()
        ttk.Label(sub_row, text="Subcarpeta:").pack(side="left")
        ttk.Entry(sub_row, textvariable=self.subfolder_var, width=30).pack(side="left", padx=5)
        ttk.Label(sub_row, text="(se creara en la raiz del SSD)", foreground="gray").pack(side="left")

        # Previsión de espacio
        space_frame = ttk.LabelFrame(frame, text="Previsión de espacio", padding=10)
        space_frame.pack(fill="x", pady=(10, 0))

        space_btn_row = ttk.Frame(space_frame)
        space_btn_row.pack(fill="x", pady=(0, 4))
        ttk.Button(space_btn_row, text="Verificar ahora", command=self._check_space_ui).pack(side="left")
        self._space_status_label = ttk.Label(space_btn_row, text="Pulsa para comprobar el espacio", foreground="gray")
        self._space_status_label.pack(side="left", padx=10)

        self._space_detail_label = ttk.Label(space_frame, text="", justify="left", foreground="gray", font=("Consolas", 8))
        self._space_detail_label.pack(anchor="w")

    def _detect_drives(self):
        self.drives_listbox.delete(0, "end")
        drives = get_all_drives()
        for d in drives:
            # Excluir C: (disco del sistema)
            if d["letter"] == "C:":
                continue
            label = d["label"] if d["label"] else "(sin nombre)"
            line = f'{d["letter"]}  |  {label}  |  {d["type"]}'
            self.drives_listbox.insert("end", line)

    def _on_drive_select(self, event):
        selection = self.drives_listbox.curselection()
        if selection:
            line = self.drives_listbox.get(selection[0])
            parts = line.split("|")
            if len(parts) >= 2:
                letter = parts[0].strip()
                label = parts[1].strip()
                self.drive_letter_var.set(letter)
                if label != "(sin nombre)":
                    self.volume_name_var.set(label)

    # ========== PESTANA AJUSTES ==========
    def _build_settings_tab(self):
        frame = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(frame, text="  Ajustes  ")

        ttk.Label(frame, text="Configuracion del backup:", font=("", 10, "bold")).pack(anchor="w", pady=(0, 10))

        # Tipo de backup
        type_frame = ttk.LabelFrame(frame, text="Tipo de Backup", padding=10)
        type_frame.pack(fill="x", pady=(0, 10))

        self.backup_type_var = tk.StringVar(value="incremental")
        ttk.Radiobutton(
            type_frame, text="Incremental (solo archivos nuevos/modificados - rapido)",
            variable=self.backup_type_var, value="incremental"
        ).pack(anchor="w")
        ttk.Radiobutton(
            type_frame, text="Completo (copia todo cada vez con carpetas por fecha)",
            variable=self.backup_type_var, value="full"
        ).pack(anchor="w")

        # Retencion
        ret_frame = ttk.LabelFrame(frame, text="Retencion (solo modo Completo)", padding=10)
        ret_frame.pack(fill="x", pady=(0, 10))

        ret_row = ttk.Frame(ret_frame)
        ret_row.pack(fill="x")

        self.max_backups_var = tk.IntVar(value=5)
        ttk.Label(ret_row, text="Maximo de backups a conservar:").pack(side="left")
        ttk.Spinbox(ret_row, from_=1, to=100, textvariable=self.max_backups_var, width=5).pack(side="left", padx=5)

        # Historial de eliminaciones
        hist_frame = ttk.LabelFrame(frame, text="Historial de eliminaciones (modo Incremental)", padding=10)
        hist_frame.pack(fill="x", pady=(0, 10))

        ttk.Label(
            hist_frame,
            text="Guarda una copia de los archivos borrados antes de que el sync los elimine del backup.",
            foreground="gray",
        ).pack(anchor="w", pady=(0, 6))

        hist_row = ttk.Frame(hist_frame)
        hist_row.pack(fill="x")

        self.history_enabled_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            hist_row, text="Activar historial", variable=self.history_enabled_var,
            command=self._toggle_history_spinbox,
        ).pack(side="left")

        ttk.Label(hist_row, text="   Snapshots a conservar:").pack(side="left")
        self.max_history_var = tk.IntVar(value=5)
        self.history_spinbox = ttk.Spinbox(
            hist_row, from_=1, to=50, textvariable=self.max_history_var, width=5
        )
        self.history_spinbox.pack(side="left", padx=5)

        # Exclusiones
        exc_frame = ttk.LabelFrame(frame, text="Patrones de Exclusion", padding=10)
        exc_frame.pack(fill="x")

        self.exclude_var = tk.StringVar()
        ttk.Label(exc_frame, text="Separados por coma:").pack(anchor="w")
        ttk.Entry(exc_frame, textvariable=self.exclude_var, width=60).pack(fill="x", pady=(5, 0))
        ttk.Label(exc_frame, text="Ej: *.tmp, Thumbs.db, desktop.ini", foreground="gray").pack(anchor="w")

    def _check_space_ui(self):
        """Calcula y muestra la previsión de espacio en la pestaña Destino."""
        self._save_config()
        self._space_status_label.config(text="Calculando…", foreground="gray")
        self._space_detail_label.config(text="")

        def _run():
            import shutil as _shutil
            try:
                drive = find_target_drive(self.config)
                if not drive:
                    self.root.after(0, lambda: self._space_status_label.config(
                        text="⚠  Unidad destino no encontrada — conéctala primero",
                        foreground="orange"
                    ))
                    return

                usage = _shutil.disk_usage(drive + "\\")
                free = usage.free
                total = usage.total

                engine = BackupEngine(self.config, self.logger)
                fmt = BackupEngine._fmt_bytes

                if self.config.backup_type == "full":
                    src_size = engine._calc_sources_size()
                    detail = (
                        f"Orígenes:       {fmt(src_size)}\n"
                        f"Destino libre:  {fmt(free)}  /  total {fmt(total)}"
                    )
                    if free < 200 * 1024 * 1024:
                        status, color = "✗  Espacio crítico — backup se abortará", "red"
                    elif free < src_size:
                        faltan = fmt(src_size - free)
                        status, color = f"✗  Insuficiente para backup completo (faltan {faltan})", "red"
                    else:
                        margin = fmt(free - src_size)
                        status, color = f"✓  Espacio suficiente  (margen: {margin})", "green"
                else:  # incremental
                    src_size = engine._calc_sources_size()
                    detail = (
                        f"Orígenes:       {fmt(src_size)}\n"
                        f"Destino libre:  {fmt(free)}  /  total {fmt(total)}"
                    )
                    if free < 200 * 1024 * 1024:
                        status, color = "✗  Espacio crítico — backup se abortará", "red"
                    elif free < 500 * 1024 * 1024:
                        status, color = "⚠  Espacio muy bajo — continúa con precaución", "orange"
                    elif free < src_size:
                        status, color = "⚠  Libre < tamaño de orígenes (primer sync puede fallar)", "orange"
                    else:
                        status, color = f"✓  Espacio disponible", "green"

                self.root.after(0, lambda: self._space_status_label.config(text=status, foreground=color))
                self.root.after(0, lambda: self._space_detail_label.config(text=detail, foreground="gray"))

            except Exception as e:
                self.root.after(0, lambda: self._space_status_label.config(
                    text=f"Error al verificar: {e}", foreground="red"
                ))

        threading.Thread(target=_run, daemon=True).start()

    def _toggle_history_spinbox(self):
        state = "normal" if self.history_enabled_var.get() else "disabled"
        self.history_spinbox.config(state=state)

    # ========== SECCION SCHEDULER ==========
    def _build_scheduler_section(self):
        frame = ttk.LabelFrame(self.root, text="Tarea Programada (Task Scheduler)", padding=10)
        frame.pack(fill="x", padx=10, pady=5)

        # Estado
        status_row = ttk.Frame(frame)
        status_row.pack(fill="x", pady=(0, 8))

        ttk.Label(status_row, text="Estado:").pack(side="left")
        self.scheduler_status_label = ttk.Label(status_row, text="Comprobando...", font=("", 9, "bold"))
        self.scheduler_status_label.pack(side="left", padx=5)

        # Botones
        btn_row = ttk.Frame(frame)
        btn_row.pack(fill="x")

        ttk.Button(btn_row, text="Guardar Config", command=self._save_config).pack(side="left", padx=(0, 5))
        ttk.Button(btn_row, text="Instalar Tarea", command=self._install_task).pack(side="left", padx=(0, 5))
        ttk.Button(btn_row, text="Desinstalar Tarea", command=self._uninstall_task).pack(side="left", padx=(0, 5))
        ttk.Button(btn_row, text="Ejecutar Ahora", command=self._run_backup_now).pack(side="left")

    def _update_scheduler_status(self):
        if self.scheduler.is_task_installed():
            self.scheduler_status_label.config(text="INSTALADA", foreground="green")
        else:
            self.scheduler_status_label.config(text="NO INSTALADA", foreground="red")

    def _install_task(self):
        self._save_config()

        # Determinar ruta del ejecutable
        if getattr(sys, 'frozen', False):
            engine_exe = os.path.join(os.path.dirname(sys.executable), "BackupEngine.exe")
        else:
            python_exe = sys.executable
            engine_script = os.path.join(APP_DIR, "backup_engine.py")
            engine_exe = f'"{python_exe}" "{engine_script}"'

        success, msg = self.scheduler.install_task(engine_exe)
        self._update_scheduler_status()
        if success:
            messagebox.showinfo("Exito", msg)
        else:
            messagebox.showerror("Error", msg)

    def _uninstall_task(self):
        success, msg = self.scheduler.uninstall_task()
        self._update_scheduler_status()
        if success:
            messagebox.showinfo("Exito", msg)
        else:
            messagebox.showerror("Error", msg)

    def _run_backup_now(self):
        """Ejecuta el backup inmediatamente en un hilo separado."""
        self._save_config()

        errors = self.config.validate()
        if errors:
            messagebox.showerror("Error de configuracion", "\n".join(errors))
            return

        self._log("Iniciando backup manual...")

        def run():
            engine = BackupEngine(self.config, self.logger)
            success = engine.run()
            if engine._lock_busy:
                self.root.after(0, lambda: messagebox.showwarning(
                    "Backup en curso",
                    "Ya hay un backup en ejecución.\nEspera a que termine antes de lanzar otro."
                ))
            elif not engine._drive_found:
                self.root.after(0, lambda: messagebox.showwarning(
                    "SSD No Detectado",
                    "No se encontró el SSD externo.\nConéctalo e intenta de nuevo."
                ))
            elif success:
                self.root.after(0, lambda: messagebox.showinfo(
                    "Backup Completado",
                    "El backup ha finalizado correctamente.\n\nYa puedes desconectar el SSD externo con seguridad."
                ))
            else:
                self.root.after(0, lambda: messagebox.showwarning(
                    "Backup con Errores",
                    "El backup finalizó con errores.\n\nRevisa el log antes de desconectar el SSD."
                ))
            self.root.after(0, lambda: self._log(
                "Backup manual completado." if success else "Backup manual fallo."
            ))
            self.root.after(0, lambda: self._load_log_tail())

        thread = threading.Thread(target=run, daemon=True)
        thread.start()

    # ========== SECCION WATCHER ==========
    def _build_watcher_section(self):
        frame = ttk.LabelFrame(
            self.root, text="Modo Vigilancia (disco siempre conectado)", padding=10
        )
        frame.pack(fill="x", padx=10, pady=5)

        ttk.Label(
            frame,
            text="Detecta cambios en tiempo real y hace backup automático tras un periodo de inactividad.",
            foreground="gray",
        ).pack(anchor="w", pady=(0, 8))

        # Debounce
        deb_row = ttk.Frame(frame)
        deb_row.pack(fill="x", pady=(0, 8))

        ttk.Label(deb_row, text="Esperar").pack(side="left")
        self.debounce_var = tk.IntVar(value=30)
        ttk.Spinbox(
            deb_row, from_=5, to=600, textvariable=self.debounce_var, width=5
        ).pack(side="left", padx=4)
        ttk.Label(deb_row, text="segundos de inactividad antes de lanzar el backup").pack(side="left")

        # Estado + botones
        btn_row = ttk.Frame(frame)
        btn_row.pack(fill="x")

        ttk.Label(btn_row, text="Estado:").pack(side="left")
        self.watcher_status_label = ttk.Label(
            btn_row, text="Comprobando…", font=("", 9, "bold")
        )
        self.watcher_status_label.pack(side="left", padx=5)

        ttk.Button(
            btn_row, text="Desinstalar inicio", command=self._uninstall_watcher
        ).pack(side="right")
        ttk.Button(
            btn_row, text="Instalar inicio automático", command=self._install_watcher
        ).pack(side="right", padx=(0, 5))

    def _update_watcher_status(self):
        if self.scheduler.is_watcher_task_installed():
            self.watcher_status_label.config(text="INSTALADO", foreground="green")
        else:
            self.watcher_status_label.config(text="NO INSTALADO", foreground="red")

    def _install_watcher(self):
        self._save_config()
        if getattr(sys, "frozen", False):
            watcher_exe = os.path.join(os.path.dirname(sys.executable), "BackupWatcher.exe")
        else:
            watcher_exe = os.path.join(APP_DIR, "watcher.py")
            watcher_exe = f'"{sys.executable}" "{watcher_exe}"'

        success, msg = self.scheduler.install_watcher_task(watcher_exe)
        self._update_watcher_status()
        if success:
            messagebox.showinfo(
                "Éxito",
                msg + "\n\nEl vigilante se iniciará automáticamente al abrir sesión.\n"
                      "También puedes lanzarlo ahora desde: Inicio > BackupTool Watcher",
            )
        else:
            messagebox.showerror("Error", msg)

    def _uninstall_watcher(self):
        success, msg = self.scheduler.uninstall_watcher_task()
        self._update_watcher_status()
        if success:
            messagebox.showinfo("Éxito", msg)
        else:
            messagebox.showerror("Error", msg)

    # ========== VISOR DE LOG ==========
    def _build_log_viewer(self):
        log_frame = ttk.LabelFrame(self.root, text="Log", padding=5)
        log_frame.pack(fill="both", expand=True, padx=10, pady=(5, 10))

        scrollbar = ttk.Scrollbar(log_frame)
        scrollbar.pack(side="right", fill="y")

        self.log_text = tk.Text(
            log_frame, height=6, font=("Consolas", 8),
            yscrollcommand=scrollbar.set, state="disabled", wrap="word",
            bg="#1e1e1e", fg="#d4d4d4"
        )
        self.log_text.pack(fill="both", expand=True)
        scrollbar.config(command=self.log_text.yview)

        ttk.Button(log_frame, text="Actualizar Log", command=self._load_log_tail).pack(anchor="e", pady=(3, 0))
        self._load_log_tail()

    def _load_log_tail(self):
        """Carga las ultimas 50 lineas del log."""
        self.log_text.config(state="normal")
        self.log_text.delete("1.0", "end")

        if os.path.exists(LOG_FILE):
            try:
                with open(LOG_FILE, "r", encoding="utf-8") as f:
                    lines = f.readlines()
                tail = lines[-50:] if len(lines) > 50 else lines
                self.log_text.insert("end", "".join(tail))
            except OSError:
                self.log_text.insert("end", "(Error al leer el log)")
        else:
            self.log_text.insert("end", "(Sin registros aun)")

        self.log_text.config(state="disabled")
        self.log_text.see("end")

    def _log(self, message):
        """Agrega un mensaje al visor de log."""
        self.log_text.config(state="normal")
        self.log_text.insert("end", message + "\n")
        self.log_text.config(state="disabled")
        self.log_text.see("end")

    # ========== GUARDAR / CARGAR ==========
    def _save_config(self):
        """Guarda la configuracion desde la UI al archivo JSON."""
        self.config.target_volume_name = self.volume_name_var.get().strip()
        self.config.target_drive_letter = self.drive_letter_var.get().strip()
        self.config.backup_subfolder = self.subfolder_var.get().strip() or "Backups"
        self.config.backup_type = self.backup_type_var.get()
        self.config.max_backups = self.max_backups_var.get()

        exclude_text = self.exclude_var.get().strip()
        if exclude_text:
            self.config.exclude_patterns = [p.strip() for p in exclude_text.split(",") if p.strip()]

        self.config.watch_debounce_seconds = self.debounce_var.get()
        self.config.max_history_snapshots = self.max_history_var.get() if self.history_enabled_var.get() else 0

        self.config.save()
        self._log("Configuracion guardada.")

    def _load_config_to_ui(self):
        """Carga la configuracion del archivo JSON a la UI."""
        # Fuentes
        self.sources_listbox.delete(0, "end")
        for source in self.config.sources:
            path = source.get("path", "")
            prefix = "[DIR]" if source.get("recursive", True) else "[FILE]"
            self.sources_listbox.insert("end", f"{prefix} {path}")

        # Destino
        self.volume_name_var.set(self.config.target_volume_name)
        self.drive_letter_var.set(self.config.target_drive_letter)
        self.subfolder_var.set(self.config.backup_subfolder)

        # Ajustes
        self.backup_type_var.set(self.config.backup_type)
        self.max_backups_var.set(self.config.max_backups)
        self.exclude_var.set(", ".join(self.config.exclude_patterns))
        self.debounce_var.set(getattr(self.config, "watch_debounce_seconds", 30))
        max_hist = getattr(self.config, "max_history_snapshots", 5)
        self.history_enabled_var.set(max_hist > 0)
        self.max_history_var.set(max_hist if max_hist > 0 else 5)
        self._toggle_history_spinbox()


def main():
    root = tk.Tk()

    # Icono (usa icono por defecto de Python si no hay uno personalizado)
    try:
        root.iconbitmap(default="")
    except Exception:
        pass

    app = BackupConfigGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
