"""Arranque real de la ventana, con sus lecturas en segundo plano."""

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
