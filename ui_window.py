"""Ventana y pantallas: recuerda donde se cerro y se adapta al monitor en el que esta.

Mismo criterio que BENJAGEST y Construgest: la posicion guardada se respeta si toca alguna
pantalla conectada; el tamano se recorta si no cabe en ella.
"""

import ctypes
import ctypes.wintypes as wt
import tkinter as tk

import customtkinter as ctk
from customtkinter.windows.widgets.scaling import CTkScalingBaseClass, ScalingTracker

from constants import WINDOW_FILE
from winutil import read_json, write_json

IDEAL = (1120, 740)      # tamano logico, antes de aplicar la escala de la pantalla
MINIMUM = (640, 480)
user32 = ctypes.WinDLL("user32")
user32.MonitorFromRect.restype = user32.MonitorFromWindow.restype = wt.HMONITOR
user32.MonitorFromWindow.argtypes = [wt.HWND, wt.DWORD]
user32.GetAncestor.restype = wt.HWND
user32.GetAncestor.argtypes = [wt.HWND, wt.UINT]


class _MonitorInfo(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT),
                ("dwFlags", wt.DWORD)]


def _work_area(monitor):
    info = _MonitorInfo(cbSize=ctypes.sizeof(_MonitorInfo))
    user32.GetMonitorInfoW(wt.HMONITOR(monitor), ctypes.byref(info))
    r = info.rcWork
    return r.left, r.top, r.right - r.left, r.bottom - r.top


def monitor_at(x, y, w, h):
    """Pantalla que toca ese rectangulo, o None si cae fuera de todas."""
    return user32.MonitorFromRect(ctypes.byref(wt.RECT(x, y, x + w, y + h)), 0)


def fit(size, area, share=0.94):
    return tuple(int(min(s, a * share)) for s, a in zip(size, area[2:]))


def rescale(size, old_area, new_area, minimum):
    """Mantiene la proporcion que ocupaba la ventana en la pantalla anterior."""
    return tuple(int(max(min(m, n), min(s / o * n, n * 0.94)))
                 for s, o, n, m in zip(size, old_area[2:], new_area[2:], minimum))


def clamp(pos, size, area):
    return tuple(int(max(a, min(p, a + n - s))) for p, s, a, n in zip(pos, size, area[:2], area[2:]))


class AdaptiveWindow(ctk.CTk):
    """Ventana que se recoloca y avisa con on_layout(ancho_logico) al cambiar de tamano."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.attributes("-alpha", 0)
        self._later = self._saver = None
        self._place()
        self.bind("<Configure>", self._on_configure, add="+")

    # Tk trabaja en pixeles reales y CustomTkinter en logicos; aqui se usan los reales.
    def _real_geometry(self, w=None, h=None, x=None, y=None):
        if w is None:
            return self.winfo_width(), self.winfo_height(), self.winfo_x(), self.winfo_y()
        tk.Tk.geometry(self, f"{int(w)}x{int(h)}+{int(x)}+{int(y)}")
        self._current_width, self._current_height = round(w / self.scale), round(h / self.scale)

    @property
    def scale(self):
        return ScalingTracker.window_dpi_scaling_dict[self]

    def _monitor(self):
        return user32.MonitorFromWindow(wt.HWND(user32.GetAncestor(self.winfo_id(), 2)), 2)

    def _place(self):
        saved = read_json(WINDOW_FILE, {}) or {}
        try:
            x, y, w, h = (int(saved[k]) for k in "xywh")
            monitor = monitor_at(x, y, w, h) if w > 0 and h > 0 else None
        except (KeyError, TypeError, ValueError):
            monitor = None
        # Colocarla primero en su pantalla y leer alli la escala, antes de crear nada dentro.
        if monitor:
            tk.Tk.geometry(self, f"400x300+{x}+{y}")
        self.update()
        ScalingTracker.window_dpi_scaling_dict[self] = ScalingTracker.get_window_dpi_scaling(self)
        self._set_scaling_values()
        area = _work_area(self._monitor())
        if monitor:
            w, h = fit((w, h), area, 1.0)
        else:
            w, h = fit([s * self.scale for s in IDEAL], area)
            x, y = area[0] + (area[2] - w) // 2, area[1] + (area[3] - h) // 3
        self.minsize(*(int(min(m, a * 0.94 / self.scale)) for m, a in zip(MINIMUM, area[2:])))
        self._real_geometry(w, h, x, y)
        self._area, self._monitor_now = area, self._monitor()
        self._normal = (w, h, x, y)
        self._start_zoomed = bool(monitor and saved.get("maximized"))

    def _set_scaling(self, new_widget_scaling, new_window_scaling):
        """CustomTkinter fijaria el tamano a la fuerza con minimo = maximo durante un segundo;
        aqui solo se anota la escala y es _adapt quien da el tamano adecuado a la pantalla."""
        CTkScalingBaseClass._set_scaling(self, new_widget_scaling, new_window_scaling)
        self._set_scaled_min_max()

    def _set_scaling_values(self):
        self._CTkScalingBaseClass__window_scaling = self.scale * ScalingTracker.window_scaling

    def reveal(self):
        self.update_idletasks()
        if self._start_zoomed:
            self.state("zoomed")
        self.attributes("-alpha", 1)
        self._settle()

    def _on_configure(self, event):
        if event.widget is not self:
            return
        if self._later:
            self.after_cancel(self._later)
        self._later = self.after(120, self._settle)

    def _settle(self):
        self._later = None
        if not self.winfo_exists() or self.state() == "iconic":
            return
        monitor = self._monitor()
        area = _work_area(monitor)
        if monitor != self._monitor_now:
            if user32.GetAsyncKeyState(1) & 0x8000:      # aun la esta arrastrando
                self._later = self.after(150, self._settle)
                return
            real = ScalingTracker.get_window_dpi_scaling(self)
            if real != self.scale:                       # CustomTkinter reescala en breve
                self._later = self.after(150, self._settle)
                return
            self._monitor_now, old = monitor, self._area
            self._area = area
            self._adapt(old, area)
        elif area != self._area:
            self._area = area                            # cambio la resolucion o la barra
        if self.state() == "normal":
            self._normal = self._real_geometry()
        self.on_layout(self.winfo_width() / self.scale)
        if self._saver:
            self.after_cancel(self._saver)
        self._saver = self.after(500, self._save)

    def _adapt(self, old, new):
        minimum = [m * self.scale for m in MINIMUM]
        zoomed = self.state() == "zoomed"
        w, h, x, y = self._normal
        w, h = rescale((w, h), old, new, minimum)
        if zoomed:
            x, y = new[0] + (new[2] - w) // 2, new[1] + (new[3] - h) // 3
            self.state("normal")
        else:
            x, y = clamp((self.winfo_x(), self.winfo_y()), (w, h), new)
        self._real_geometry(w, h, x, y)
        self._normal = (w, h, x, y)
        if zoomed:
            self.after(50, lambda: self.state("zoomed"))

    def _save(self):
        self._saver = None
        try:
            w, h, x, y = self._normal
            if self.state() == "zoomed":
                x, y = self.winfo_rootx(), self.winfo_rooty()
            write_json(WINDOW_FILE, {"x": x, "y": y, "w": w, "h": h,
                                     "maximized": self.state() == "zoomed"})
        except (OSError, tk.TclError):
            pass

    def on_layout(self, width):
        """Lo redefine la aplicacion."""
