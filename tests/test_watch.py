"""Copias por carpetas cambiadas y copia final al apagar."""

import ctypes
import json
import logging
import os
import random
import shutil
import threading
import time

import pytest
from watchdog.observers import Observer

import backup_engine as be
import watcher as wt
from backup_config import BackupConfig
from shutdown_blocker import ShutdownBlocker
from test_engine import env  # noqa: F401


def scoped(env, folders):
    e = be.BackupEngine(env.config, logging.getLogger("t"), on_progress=lambda d: None)
    e.changes = {"src": folders}
    result = e.run_to(str(env.root), ["src"])
    return e.reports[0], result


def tree(root):
    out = {}
    for folder, dirs, files in os.walk(root):
        rel = os.path.relpath(folder, root)
        out[rel] = None
        for n in files:
            with open(os.path.join(folder, n), "rb") as f:
                out[os.path.join(rel, n)] = f.read()
    return out


def test_solo_mira_la_carpeta_cambiada(env):
    env.write("a/x.txt"), env.write("b/y.txt"), env.write("b/c/z.txt")
    env.run()
    env.write("a/x.txt", "nuevo", 10), env.write("b/y.txt", "otro!", 10)
    r, _ = scoped(env, {"a": False})
    assert (r.files, r.changed) == (1, 1)
    assert env.copy("a/x.txt").read_text() == "nuevo" and env.copy("b/y.txt").read_text() == "hola"


def test_carpetas_nuevas_y_borradas(env):
    env.write("a/x.txt"), env.write("b/c/z.txt")
    env.run()
    shutil.rmtree(env.src / "b"); env.write("n/m/k.txt")
    r, _ = scoped(env, {"b\\c": False, "n\\m": False})
    assert (r.new, r.deleted) == (1, 1)
    assert tree(env.src) == tree(env.root / "src")
    assert env.history().search("z.txt")          # lo borrado sigue en el historial


def test_origen_vacio_tampoco_borra_por_carpetas(env):
    for i in range(30):
        env.write(f"d/{i}.txt")
    env.run()
    shutil.rmtree(env.src / "d")
    r, result = scoped(env, {"": False})
    assert result == be.ERROR and len(os.listdir(env.copy("d"))) == 30


def test_respeta_exclusiones_y_bases_de_datos(env):
    env.config.exclude_patterns = ["node_modules"]
    env.write("node_modules/p/a.js"), env.write("bd/ibdata1"), env.write("bd/t/x.ibd")
    env.run()
    env.write("bd/t/x.ibd", "nuevo", 10)
    r, _ = scoped(env, {"bd\\t": False, "node_modules\\p": True})
    assert (r.changed, r.versions) == (1, 0) and not env.copy("node_modules").exists()


def test_el_resumen_conserva_lo_que_no_se_miro():
    old = {"files": 100, "size": 5, "notes": ["n"], "failed": None, "problem_count": 2,
           "problems": [{"archivo": "a\\x", "motivo": "m"}, {"archivo": "b\\y", "motivo": "m"}]}
    r = be.SourceReport({"dest": "s", "path": "p"})
    r.scope, r.new = {"a": False}, 3
    d = r.merged(old)
    assert (d["files"], d["size"], d["notes"], d["problem_count"], d["result"]) == (103, 5, ["n"], 1, "avisos")
    json.dumps(d)


@pytest.mark.parametrize("seed", range(4))
def test_cambios_al_azar_vistos_por_el_vigilante(env, seed):
    """Lo que avisa Windows de verdad tiene que bastar para dejar la copia igual."""
    rnd, clock = random.Random(seed), iter(range(1, 10 ** 6))
    for i in range(40):
        env.write(f"d{i % 5}/s{i % 3}/f{i}.txt", str(i))
    env.run()
    w = wt.BackupWatcher.__new__(wt.BackupWatcher)
    w.paused, w.lock, w.schedule = False, threading.Lock(), wt.Schedule(0, 0, 0)
    obs = Observer()
    obs.schedule(wt.ChangeHandler(lambda e, p: w.on_change("src", str(env.src), e, p), []),
                 str(env.src), recursive=True)
    obs.start()
    try:
        for _round in range(6):
            for _ in range(25):
                dirs = [d for d, _s, _f in os.walk(env.src)]
                files = [os.path.join(d, f) for d, _s, fs in os.walk(env.src) for f in fs]
                op, where, n = rnd.random(), rnd.choice(dirs), next(clock)
                try:
                    if op < .35 or len(files) < 10:
                        env.write(os.path.relpath(os.path.join(where, f"n{n}.txt"), env.src), "v" * n)
                    elif op < .55:
                        env.write(os.path.relpath(rnd.choice(files), env.src), "m" * n, -n)
                    elif op < .65:
                        os.remove(rnd.choice(files))
                    elif op < .75:
                        os.rename(rnd.choice(files), os.path.join(where, f"r{n}.txt"))
                    elif op < .85:
                        os.makedirs(os.path.join(where, f"c{n}", "x"))
                    elif op < .95 and where != str(env.src):
                        os.rename(where, os.path.join(env.src, f"mv{n}"))
                    elif where != str(env.src):
                        shutil.rmtree(where)
                        env.write(os.path.relpath(os.path.join(where, "otra.txt"), env.src), "z" * n)
                except PermissionError:
                    pass
            threading.Event().wait(1.5)
            with w.lock:
                taken = w.schedule.started()
            assert taken["src"] is not None
            _, result = scoped(env, taken["src"])
            assert result == be.OK and tree(env.src) == tree(env.root / "src")
    finally:
        obs.stop(); obs.join()


def test_ruta_relativa():
    assert wt.relative("C:\\a", "C:\\A\\b\\c") == "b\\c" and wt.relative("C:\\a", "C:\\a") == ""
    assert wt.relative("C:\\a", "C:\\ab") is None and wt.relative(None, "C:\\a") is None


def test_reintenta_lo_que_no_se_dejo_copiar_pero_no_siempre():
    s = wt.Schedule(0, 10, 60); s.next_full = 10 ** 9
    s.change("A", 1, "x")
    now = 100
    for _ in range(wt.RETRIES):
        t = s.started(); s.finished(now, False, True, t, again=True)
        assert s.due(now + 200) is None and s.due(now + 400) == {"A"}
        now += 400
    t = s.started(); s.finished(now, False, True, t, again=True)
    assert not s.pending


def test_muchas_carpetas_pasan_a_origen_entero():
    s = wt.Schedule(0, 10, 60)
    for i in range(wt.MAX_FOLDERS + 1):
        s.change("A", i, f"c{i}")
    s.change("A", 1000, "otra")
    assert s.pending == {"A": None}


def test_tiempos_nuevos_solo_si_no_se_habian_cambiado(tmp_path):
    p = tmp_path / "c.json"
    for data, wanted in (({"watch_debounce_seconds": 30, "min_interval_minutes": 5}, (10, 1)),
                         ({"watch_debounce_seconds": 45, "min_interval_minutes": 20}, (45, 20)),
                         ({"config_version": 2, "watch_debounce_seconds": 30,
                           "min_interval_minutes": 5}, (30, 5))):
        p.write_text(json.dumps(data))
        c = BackupConfig.load(str(p))
        assert (c.watch_debounce_seconds, c.min_interval_minutes) == wanted


def ask(hwnd):
    """La misma pregunta que hace Windows al apagar."""
    user32 = ctypes.WinDLL("user32")
    user32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
    return user32.SendMessageW(hwnd, 0x0011, None, None)


@pytest.fixture
def watcher(monkeypatch):
    w = wt.BackupWatcher()
    w.connected = True
    done = []

    class Engine:
        def __init__(self, *_):
            pass

        def run(self, only, changes):
            done.append((only, changes))
            return 0
    monkeypatch.setattr(wt, "BackupEngine", Engine)
    monkeypatch.setattr(wt.time, "sleep", lambda s, real=time.sleep: real(min(s, .3)))
    w.start_guard()
    yield w, done
    w.guard.stop()


def test_apagar_sin_cambios_no_espera(watcher):
    w, done = watcher
    assert ask(w.guard._hwnd) == 1 and not done


def test_apagar_con_cambios_copia_y_suelta(watcher):
    w, done = watcher
    w.schedule.change("A", 0, "x")
    guard = w.guard
    assert ask(guard._hwnd) == 0                 # Windows espera
    guard._thread.join(5)
    assert not guard._thread.is_alive()          # y despues puede seguir
    assert done == [(["A"], {"A": {"x": False}})] and not w.schedule.pending
    time.sleep(.3); time.sleep(.3); time.sleep(.3)
    assert not w.closing and ask(w.guard._hwnd) == 1   # apagado cancelado: vuelve a vigilar


def test_en_pausa_o_sin_disco_no_espera(watcher):
    w, _ = watcher
    w.schedule.change("A", 0, "x")
    w.connected = False
    assert ask(w.guard._hwnd) == 1


def test_recien_guardado_y_apagado(watcher, tmp_path, monkeypatch):
    """El aviso de Windows tarda un poco en llegar: no se puede contestar que no hay nada."""
    monkeypatch.undo()
    w, _ = watcher
    copied = []
    w.copy_here = lambda taken: copied.append(taken) or 0
    w.config.sources = [{"path": str(tmp_path), "dest": "A"}]
    w.apply_config()
    time.sleep(.5)
    try:
        (tmp_path / "x.txt").write_text("x")
        assert ask(w.guard._hwnd) == 0
        w.guard._thread.join(5)
        assert copied == [{"A": {"": False}}]
    finally:
        w.observer.stop(); w.observer.join()
