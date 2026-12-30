"""Dialogos de verdad, pulsando sus botones. Lo unico simulado es el aviso de Windows."""

import tkinter

import customtkinter as ctk
import pytest

import config_gui
import permissions
import updater


@pytest.fixture(scope="module")
def window():
    patch = pytest.MonkeyPatch()
    patch.setattr(updater, "check", lambda: updater.CheckResult("current", "9"))
    patch.setattr(permissions, "can_request", lambda: True)
    patch.setattr(permissions, "granted", lambda: False)
    patch.setattr(config_gui.App, "background", lambda *a: None)
    patch.setattr(config_gui.App, "ensure_watcher", lambda self: None)
    poll = config_gui.App._poll
    patch.setattr(config_gui.App, "_poll", lambda self: None)
    app = config_gui.App()
    app.update()
    patch.setattr(config_gui.App, "_poll", poll)
    app.errors = []
    patch.setattr(app, "report_callback_exception", lambda *e: app.errors.append(e[1]))
    app.update()
    yield app
    app.destroy()
    patch.undo()


@pytest.fixture
def app(window, monkeypatch):
    window.granted, window.update_info, window.errors[:] = False, None, []
    window.config_data.ask_permissions = True
    window.refresh_banner()
    yield window
    assert window.errors == []


def buttons(widget):
    for child in widget.winfo_children():
        if isinstance(child, ctk.CTkButton):
            yield child
        yield from buttons(child)


def press(app, *texts):
    """Programa clics en los dialogos que vayan saliendo y devuelve los titulos vistos."""
    seen, pending = [], list(texts)

    def step(tries=0):
        # CustomTkinter atiende eventos mientras construye el dialogo: esperar a ver el boton
        for dialog in app.winfo_children():
            if isinstance(dialog, tkinter.Toplevel):
                for b in buttons(dialog):
                    if b.cget("text") == pending[0] and b.winfo_viewable():
                        seen.append(dialog.title())
                        pending.pop(0)
                        if pending:
                            app.after(50, step)
                        b.invoke()
                        return
        if tries < 400:
            app.after(50, lambda: step(tries + 1))
    app.after(150, step)
    return seen


def banner(app):
    return bool(app.banner.grid_info())


def test_guardar_pide_permiso_y_el_aviso_desaparece(app, monkeypatch):
    monkeypatch.setattr(permissions, "request", lambda hwnd=None: "ok")
    assert banner(app)
    seen = press(app, "Dar permiso")
    assert app.save()
    assert seen == ["Permiso de Windows"]
    assert app.granted and not banner(app)
    # una lectura empezada antes de conceder no lo hace reaparecer
    app._environment_ready((None, None, 0, False, 0))
    assert not banner(app)


def test_con_permiso_no_se_vuelve_a_pedir(app, monkeypatch):
    monkeypatch.setattr(permissions, "request", lambda hwnd=None: pytest.fail("no debe pedirlo"))
    app.granted = True
    app.refresh_banner()
    assert app.save() and not banner(app)


@pytest.mark.parametrize("result,title", [("denied", "Permiso no concedido"),
                                          ("error", "No se pudo completar")])
def test_si_no_se_concede_lo_dice(app, monkeypatch, result, title):
    monkeypatch.setattr(permissions, "request", lambda hwnd=None: result)
    seen = press(app, "Dar permiso", "Entendido")
    assert app.ask_permission() is False
    assert seen == ["Permiso de Windows", title] and banner(app)


def test_ofrecer_actualizacion(app, monkeypatch):
    started = []
    monkeypatch.setattr(updater, "installed", lambda: True)
    monkeypatch.setattr(app, "run_update", started.append)
    app.granted = True
    app.update_info = updater.CheckResult("new", "9.9", notes="- Novedad")
    app.refresh_banner()
    assert banner(app)
    seen = press(app, "Actualizar")
    app.offer_update()
    assert seen == ["Actualizar"] and started == [app.update_info]


def test_detalles_de_una_carpeta(app):
    seen = press(app, "Entendido")
    config_gui.ui.message(app, "Detalles", "x " * 400)
    assert seen == ["Detalles"]


def test_detalles_con_problemas(app):
    seen = press(app, "Cerrar")
    app.pages["home"].details({"name": "Documentos", "notes": ["Nota"], "problem_count": 1,
                               "problems": [{"archivo": "a.txt", "motivo": "En uso"}]})
    assert seen == ["Documentos"]


def test_progreso_de_la_actualizacion(app, monkeypatch):
    now = __import__("time").time() + 60
    states = [{"state": "downloading", "done": 5, "total": 10, "time": now},
              {"state": "waiting", "message": "Esperando", "time": now},
              {"state": "installing", "time": now},
              {"state": "failed", "message": "Sin red", "time": now}]
    shown, done = [], tkinter.BooleanVar(app, False)
    monkeypatch.setattr(permissions, "run_task", lambda name: True)
    monkeypatch.setattr(updater, "status", lambda: states.pop(0))
    monkeypatch.setattr(config_gui.ui, "message", lambda a, t, x, ok="": (shown.append((t, x)), done.set(True)))
    app.run_update(updater.CheckResult("new", "9.9"))
    app.wait_variable(done)
    assert shown == [("No se pudo actualizar", "Sin red")] and not states
    assert not [w for w in app.winfo_children() if isinstance(w, tkinter.Toplevel)]


def test_progreso_visible_en_todas_las_paginas(app, monkeypatch):
    side, clock, progress = app.copying, [100.0], [None]
    monkeypatch.setattr(config_gui.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(config_gui, "is_running", lambda name: progress[0] is not None)
    monkeypatch.setattr(config_gui, "read_json", lambda path, default=None: (
        progress[0] if path == config_gui.PROGRESS_FILE else {"result": "avisos"}))
    monkeypatch.setattr(app, "after", lambda *a: None)  # refresco a mano, sin repetirse
    for wide in (True, False):
        app.wide = None
        app.on_layout(1200 if wide else 700)
        progress[0] = {"source": "Documents", "phase": "Copiando", "total": 10, "done": 4}
        app._poll()
        for page in app.pages:
            app.show(page)
            app.update()
            assert side.winfo_viewable() and side.bar.get() == 0.4
        progress[0] = None
        app._poll()     # al terminar ensena el resultado
        assert side.head.cget("text") == "Terminada, con avisos"
        clock[0] += 10
        app._poll()     # y luego se quita
        app.update()
        assert not side.winfo_viewable()


def test_abierta_a_mitad_de_copia_ensena_las_carpetas(app, monkeypatch):
    home = app.pages["home"]
    drawn = []
    monkeypatch.setattr(home, "show_rows", drawn.append)
    progress = {"source": "Documents", "phase": "Copiando", "total": 10, "done": 4}
    home.busy_sig = None
    for _ in range(3):
        home.update_state({"when": "2026-01-01T10:00:00", "result": "ok"}, progress)
    assert len(drawn) == 1      # se dibuja, y solo una vez
