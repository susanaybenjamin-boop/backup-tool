"""Arranque real de la ventana, con sus lecturas en segundo plano."""

import os
import subprocess
import sys
import time

import config_gui
import permissions
import updater


def test_arranca_y_refresca_sin_errores(monkeypatch):
    reads, errors, state = [], [], [False]
    monkeypatch.setattr(updater, "check", lambda: updater.CheckResult("current", "9"))
    monkeypatch.setattr(permissions, "can_request", lambda: True)
    monkeypatch.setattr(permissions, "granted", lambda: reads.append(1) or state[0])
    monkeypatch.setattr(config_gui.App, "ensure_watcher", lambda self: None)
    monkeypatch.setattr(config_gui.App, "report_callback_exception", lambda s, *e: errors.append(e[1]))
    app = config_gui.App()

    def wait(condition):
        end = time.time() + 15
        while not condition() and time.time() < end and not errors:
            app.update()
            time.sleep(.01)
        assert not errors and condition()

    try:
        wait(lambda: app.banner.grid_info())          # sin permiso: aviso
        state[0] = True
        app.background(app._read_environment, app._environment_ready)
        wait(lambda: not app.banner.grid_info())      # concedido por fuera: desaparece solo
        for page in app.pages:
            app.show(page)
            app.update()
        assert reads and app.granted and not errors
    finally:
        app.destroy()


HILOS = """
import conftest, gc, sys, threading, time, tkinter as tk
import config_gui, permissions, updater
updater.check = lambda: updater.CheckResult("current", "9")
permissions.can_request = lambda: False
config_gui.App.ensure_watcher = lambda self: None
app = config_gui.App()
main, seen = threading.get_ident(), []
class Variable(tk.StringVar):
    def __del__(self):
        seen.append(threading.get_ident() == main)
        if seen[-1]:  # desde otro hilo es lo que dejaba la ventana colgada
            super().__del__()
class Page: pass
def litter():
    for _ in range(50):
        p = Page(); p.me = p; p.var = Variable(app)
def work():
    for _ in range(30):
        keep = [[] for _ in range(20000)]
gc.collect()
litter()
app.background(work, lambda r: app.after(4000, app.close))
app.mainloop()
print("limpiadas", len(seen), "fuera", seen.count(False))
"""


def test_la_memoria_solo_se_limpia_desde_la_ventana():
    here = os.path.dirname(os.path.abspath(__file__))
    r = subprocess.run([sys.executable, "-c", HILOS], cwd=here, capture_output=True, text=True,
                       timeout=60, env={**os.environ, "PYTHONPATH": os.pathsep.join([here, os.path.dirname(here), *sys.path])})
    assert "limpiadas 50 fuera 0" in r.stdout, r.stdout + r.stderr
