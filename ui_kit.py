"""Piezas visuales comunes: colores, letra, iconos, tarjetas, tablas y dialogos."""

import os
import tkinter as tk
from tkinter import ttk

import customtkinter as ctk
from customtkinter.windows.widgets.core_rendering import CTkCanvas
from customtkinter.windows.widgets.core_widget_classes import CTkBaseClass
from PIL import Image, ImageDraw, ImageFont

from ui_window import AdaptiveWindow, _work_area  # noqa: F401

# (claro, oscuro)
BG = ("#f3f6f4", "#121815")
CARD = ("#ffffff", "#1b2420")
LINE = ("#dfe6e2", "#2a3630")
TEXT = ("#16211b", "#e9efec")
MUTED = ("#5a6a62", "#9cada4")
ACCENT = ("#1a7a4c", "#2f9d68")
ACCENT_HOVER = ("#146340", "#278758")
KNOB = ("#0f4a2e", "#ffffff")  # blanco se perderia sobre la tarjeta blanca
CHOSEN = ("#b9dcc8", "#2b6f4c")
SOFT = ("#e8efeb", "#26322c")
SOFT_HOVER = ("#dbe5df", "#304038")
SIDE = ("#0f2a1e", "#0c1410")
SIDE_ON = ("#1d4532", "#1c2f25")
SIDE_TEXT = ("#d9e7df", "#c9d8d0")
OK, WARN, BAD, INFO = (("#1a7a4c", "#4cc38a"), ("#a86200", "#f0b14a"),
                       ("#b93434", "#f27c7c"), ("#2563c9", "#7fb0ff"))
STATE_COLOR = {"ok": OK, "avisos": WARN, "error": BAD, "busy": INFO, "none": MUTED}

FAMILY = "Segoe UI"
ICON_FONTS = [r"C:\Windows\Fonts\SegoeIcons.ttf", r"C:\Windows\Fonts\segmdl2.ttf"]
GLYPH = {"home": 0xE80F, "folder": 0xE8B7, "restore": 0xE81C, "activity": 0xE9D9,
         "settings": 0xE713, "ok": 0xE73E, "avisos": 0xE7BA, "error": 0xE711, "busy": 0xE895,
         "none": 0xE946, "file": 0xE8A5, "drive": 0xEDA2}


# CustomTkinter fuerza el refresco de la ventana (update_idletasks) cada vez que dibuja una
# pieza. Si eso ocurre dentro de otro refresco se llama a si mismo sin fin y la ventana se
# queda colgada. No hace falta: Tk ya refresca solo en cuanto queda libre.
CTkCanvas.update_idletasks = CTkBaseClass.update_idletasks = lambda self: None


_scrollbar_set = ctk.CTkScrollbar.set
THUMB, THUMB_HOVER = ("#c2cec8", "#3b4a43"), ("#9fb0a7", "#52645b")


def _quiet_scrollbar_set(self, start, end):
    """La barra solo se ve cuando hay algo que desplazar."""
    needed = float(start) > 0 or float(end) < 1
    if needed != getattr(self, "_needed", None):
        self._needed = needed
        self.configure(button_color=THUMB if needed else self._bg_color,
                       button_hover_color=THUMB_HOVER if needed else self._bg_color)
    _scrollbar_set(self, start, end)


ctk.CTkScrollbar.set = _quiet_scrollbar_set


def enable_button(b, on, kind="soft"):
    b.configure(state="normal" if on else "disabled",
                fg_color=ACCENT if on and kind == "primary" else SOFT)


def font(size=13, weight="normal"):
    return ctk.CTkFont(FAMILY, size, weight)


def _glyph(name, color, size):
    n = size * 4
    img = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    for path in ICON_FONTS:
        if os.path.exists(path):
            ImageDraw.Draw(img).text((n / 2, n / 2), chr(GLYPH[name]), fill=color, anchor="mm",
                                     font=ImageFont.truetype(path, int(n * .92)))
            break
    return img


def icon(name, color=TEXT, size=18):
    light, dark = (color, color) if isinstance(color, str) else color
    return ctk.CTkImage(_glyph(name, light, size), _glyph(name, dark, size), (size, size))


def label(master, text="", size=13, weight="normal", color=TEXT, wrap=True, **kw):
    w = ctk.CTkLabel(master, text=text, font=font(size, weight), text_color=color,
                     anchor=kw.pop("anchor", "w"), justify="left", **kw)
    if wrap:
        auto_wrap(w)
    return w


def auto_wrap(widget):
    """El texto se parte segun el sitio que tenga, en cualquier pantalla."""
    last = [0]

    def resize(event):
        width = int(event.width / widget._get_widget_scaling()) - 4
        if width > 60 and abs(width - last[0]) > 3:
            last[0] = width
            widget.configure(wraplength=width)
    # tk.Misc.bind y no widget.bind: el de CustomTkinter avisa tambien por el texto interior,
    # que mide otra cosa, y el ajuste saltaria de un ancho a otro sin fin.
    tk.Misc.bind(widget, "<Configure>", resize, add="+")


def button(master, text, command, kind="soft", **kw):
    style = {"primary": dict(fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color="#ffffff"),
             "soft": dict(fg_color=SOFT, hover_color=SOFT_HOVER, text_color=TEXT),
             "danger": dict(fg_color="transparent", hover_color=SOFT_HOVER, text_color=BAD)}[kind]
    kw.setdefault("height", 34)
    kw.setdefault("width", 0)
    return ctk.CTkButton(master, text=text, command=command, corner_radius=8,
                         font=font(13, "bold" if kind == "primary" else "normal"),
                         text_color_disabled=MUTED, **{**style, **kw})


def card(master, title=None, **kw):
    frame = ctk.CTkFrame(master, fg_color=CARD, corner_radius=12, border_width=1,
                         border_color=LINE, **kw)
    if title:
        label(frame, title, 15, "bold").pack(fill="x", padx=18, pady=(14, 6))
    return frame


def entry(master, variable, width=160, **kw):
    return ctk.CTkEntry(master, textvariable=variable, width=width, height=34, corner_radius=8,
                        border_width=1, border_color=LINE, fg_color=BG, text_color=TEXT,
                        font=font(), **kw)


def switch(master, text, variable, command=None):
    return ctk.CTkSwitch(master, text=text, variable=variable, command=command, font=font(),
                         text_color=TEXT, progress_color=ACCENT,
                         fg_color=THUMB, button_color=KNOB, button_hover_color=KNOB)


class ScrollPage(ctk.CTkScrollableFrame):
    def __init__(self, master):
        super().__init__(master, fg_color=BG, corner_radius=0)
        self.grid_columnconfigure(0, weight=1)


class Table(ctk.CTkFrame):
    """Tabla con el aspecto de la aplicacion. Aguanta miles de filas sin arrastrarse."""

    def __init__(self, master, columns, on_select=None, height=6):
        super().__init__(master, fg_color="transparent", width=120, height=34 + 30 * height)
        # El ancho de las columnas no debe influir en el de la tarjeta: se empujarian el uno
        # al otro sin parar y la ventana se bloquearia al cambiar de tamano o de pantalla.
        self.pack_propagate(False)
        self._columns = columns
        self._style = f"T{id(self)}.Treeview"
        self.tree = ttk.Treeview(self, columns=[c[0] for c in columns], show="headings",
                                 style=self._style, height=height, selectmode="browse")
        bar = ctk.CTkScrollbar(self, command=self.tree.yview)
        self.tree.configure(yscrollcommand=bar.set)
        self.tree.pack(side="left", fill="both", expand=True)
        bar.pack(side="right", fill="y")
        if on_select:
            self.tree.bind("<<TreeviewSelect>>", lambda e: on_select(self.selected()))
        self.restyle()

    def restyle(self):
        """Reaplica colores y medidas; hace falta al cambiar de tema o de pantalla."""
        i = 1 if ctk.get_appearance_mode() == "Dark" else 0
        k = self._get_widget_scaling()
        s = ttk.Style(self)
        s.theme_use("clam")
        s.configure(self._style, background=CARD[i], fieldbackground=CARD[i], foreground=TEXT[i],
                    rowheight=int(30 * k), borderwidth=0, relief="flat", font=(FAMILY, -int(13 * k)))
        s.configure(self._style + ".Heading", background=CARD[i], foreground=MUTED[i], relief="flat",
                    borderwidth=0, font=(FAMILY, -int(12 * k)), padding=(4, 4))
        s.map(self._style, background=[("selected", SOFT[i])], foreground=[("selected", TEXT[i])])
        s.map(self._style + ".Heading", background=[("active", CARD[i])])
        s.layout(self._style, [("Treeview.treearea", {"sticky": "nswe"})])
        for name, title, width, stretch in self._columns:
            self.tree.heading(name, text=title, anchor="w")
            self.tree.column(name, width=int(width * k), minwidth=int(50 * k), stretch=stretch,
                             anchor="w")
        for tag, color in STATE_COLOR.items():
            self.tree.tag_configure(tag, foreground=color[i])

    def fill(self, rows):
        """rows: [(id, valores, etiqueta)]"""
        self.tree.delete(*self.tree.get_children())
        for iid, values, tag in rows:
            self.tree.insert("", "end", iid=iid, values=values, tags=(tag,) if tag else ())

    def selected(self):
        chosen = self.tree.selection()
        return chosen[0] if chosen else None


class Dialog(ctk.CTkToplevel):
    """Dialogo modal que sale en la misma pantalla que la aplicacion y nunca se sale de ella."""

    def __init__(self, app, title, width=460):
        super().__init__(app, fg_color=CARD)
        self.app, self.answer, self._text_width = app, None, width
        self.withdraw()
        self.title(title)
        self.transient(app)
        try:
            self.iconbitmap(app.icon_file)
        except tk.TclError:
            pass  # sin icono propio, pero el dialogo sale
        self.resizable(False, False)
        self.foot = ctk.CTkFrame(self, fg_color="transparent")
        self.foot.pack(side="bottom", fill="x", padx=22, pady=(8, 18))
        self.body = ctk.CTkFrame(self, fg_color="transparent", width=width)
        self.body.pack(fill="both", expand=True, padx=22, pady=(18, 4))
        self.bind("<Escape>", lambda e: self.close(None))
        self.protocol("WM_DELETE_WINDOW", lambda: self.close(None))

    def text(self, text, size=13, weight="normal", color=TEXT):
        w = label(self.body, text, size, weight, color, wrap=False, wraplength=self._text_width)
        w.pack(fill="x", pady=(0, 10))
        return w

    def add_button(self, text, answer, kind="soft"):
        b = button(self.foot, text, lambda: self.close(answer), kind)
        b.pack(side="right", padx=(8, 0))
        return b

    def after(self, ms, func=None, *args):
        """CustomTkinter deja temporizadores que saltan con el dialogo ya cerrado."""
        if func is None:
            return super().after(ms)

        def guarded():
            try:
                if self.winfo_exists():
                    func(*args)
            except tk.TclError:
                if self.winfo_exists():
                    raise
        return super().after(ms, guarded)

    def close(self, answer):
        self.answer = answer
        self.grab_release()
        self.destroy()

    def _natural_size(self):
        """CustomTkinter fija el tamano al cambiar de escala, aunque falten textos por poner."""
        tk.Toplevel.geometry(self, "")

    def show(self, wait=True):
        self._natural_size()
        self.update_idletasks()
        w, h = self.winfo_reqwidth(), self.winfo_reqheight()
        ax, ay, aw, ah = _work_area(self.app._monitor())
        x = self.app.winfo_rootx() + (self.app.winfo_width() - w) // 2
        y = self.app.winfo_rooty() + (self.app.winfo_height() - h) // 3
        x, y = max(ax, min(x, ax + aw - w)), max(ay, min(y, ay + ah - h - 40))
        tk.Toplevel.geometry(self, f"+{x}+{y}")
        self.deiconify()
        self.lift()
        self.after(50, self._grab)
        self.after(300, self._natural_size)  # por si la pantalla tiene otra escala
        if wait:
            self.app.wait_window(self)
        return self.answer

    def _grab(self):
        try:
            self.grab_set()
            self.focus_force()
        except tk.TclError:
            pass


def message(app, title, text, ok="Entendido"):
    d = Dialog(app, title)
    d.text(title, 17, "bold")
    d.text(text)
    d.add_button(ok, True, "primary")
    return d.show()


def confirm(app, title, text, yes, no="Cancelar"):
    d = Dialog(app, title)
    d.text(title, 17, "bold")
    d.text(text)
    d.add_button(yes, True, "primary")
    d.add_button(no, False)
    return bool(d.show())
