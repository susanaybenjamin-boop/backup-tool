import logging
import os
import stat
import subprocess
from datetime import datetime, timedelta

import pytest

import backup_engine as be
from backup_config import BackupConfig
from history import HistoryStore, restore_file
from winutil import long_path

T0 = datetime(2026, 12, 30, 10, 0, 0)


class Env:
    def __init__(self, tmp):
        self.src, self.root, self.db = tmp / "src", tmp / "copia", str(tmp / "h.db")
        self.src.mkdir()
        self.config = BackupConfig()
        self.config.add_source(str(self.src))

    def write(self, rel, text="hola", age=1000):
        p = self.src / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.exists():
            os.chmod(p, stat.S_IWRITE)
        p.write_text(text)
        t = T0.timestamp() - age
        os.utime(p, (t, t))
        return p

    def run(self, hours=0, only=None):
        e = be.BackupEngine(self.config, logging.getLogger("t"), on_progress=lambda d: None)
        e.now = T0 + timedelta(hours=hours)
        e.stamp = e.now.strftime(be.STAMP_FORMAT)
        self.engine = e
        self.result = e.run_to(str(self.root), only)
        return e.reports[0]

    def copy(self, rel):
        return self.root / "src" / rel

    def history(self):
        return HistoryStore(str(self.root), self.db)


@pytest.fixture
def env(tmp_path, monkeypatch):
    e = Env(tmp_path)
    monkeypatch.setattr(be, "HistoryStore", lambda root: HistoryStore(root, e.db))
    monkeypatch.setattr(be.time, "sleep", lambda s: None)
    return e


def test_copia_y_segunda_pasada_sin_cambios(env):
    env.write("a.txt"), env.write("sub/b.txt")
    (env.src / "vacia").mkdir()
    r = env.run()
    assert (r.new, env.result) == (2, "ok")
    assert env.copy("sub/b.txt").read_text() == "hola" and env.copy("vacia").is_dir()
    r = env.run(1)
    assert (r.new, r.changed, r.deleted, r.files) == (0, 0, 0, 2)


def test_modificado_guarda_la_version_anterior(env):
    env.write("a.txt", "buena"), env.run()
    env.write("a.txt", "corrupta", age=5)
    r = env.run(1)
    assert (r.changed, r.versions) == (1, 1)
    assert env.copy("a.txt").read_text() == "corrupta"
    h = env.history()
    (stamp, _s, _m, reason), = h.versions("src", "a.txt")
    assert reason == "modificado" and open(h.path_of(stamp, "src", "a.txt")).read() == "buena"


def test_volver_a_un_archivo_mas_antiguo_tambien_se_copia(env):
    env.write("a.txt", "nuevo", age=10), env.run()
    env.write("a.txt", "viejo", age=99999), env.run(1)
    assert env.copy("a.txt").read_text() == "viejo"


def test_una_version_por_hora(env):
    env.write("a.txt", "1"), env.run()
    for i, h in enumerate((1, 1.2, 1.5, 2.1)):
        env.write("a.txt", "x" * (i + 5), age=100 - i), env.run(h)
    assert len(env.history().versions("src", "a.txt")) == 2


def test_borrado_va_al_historial_y_se_restaura(env, tmp_path):
    p = env.write("d/a.txt", "valioso"); env.write("otro.txt"); env.run()
    p.unlink(); p.parent.rmdir()
    r = env.run(1)
    assert r.deleted == 1 and not env.copy("d").exists()
    h = env.history()
    (source, rel, n, stamp), = h.search("A.TXT")
    assert restore_file(h.path_of(stamp, source, rel), str(p)) is None
    assert p.read_text() == "valioso"
    p.write_text("de ahora")
    kept = restore_file(h.path_of(stamp, source, rel), str(p))
    assert p.read_text() == "valioso" and open(kept).read() == "de ahora"


def test_limpieza_borra_solo_lectura_y_conserva_lo_reciente(env):
    """El fallo de la 1.0: los objetos de .git son de solo lectura."""
    for h in (0, 24 * 20, 24 * 40):
        p = env.write(".git/objects/ab", "x"); os.chmod(p, stat.S_IREAD); env.write("fijo"); env.run(h)
        os.chmod(p, stat.S_IWRITE); p.unlink(); env.run(h + 1)
    assert env.result == "ok"
    assert len(env.history().stamps()) == 2


def test_tope_de_tamano_conserva_la_ultima(env):
    env.config.history_max_gb = 0
    for i in range(3):
        env.write("a", "x" * (i + 1), age=i * 10), env.run(i * 2)
    h = env.history()
    assert h.prune(30, 1, T0)[1] == []
    assert len(h.stamps()) == 1


def test_historial_antiguo_se_indexa(env):
    old = env.root / "_historial" / "2026-12-20_100000" / "src" / "x.txt"
    old.parent.mkdir(parents=True); old.write_text("viejo")
    env.write("a"); env.run()
    assert env.history().search("x.txt")[0][:2] == ("src", "x.txt")


def test_archivo_solo_lectura_modificado(env):
    p = env.write("a", "1"); os.chmod(p, stat.S_IREAD); env.run()
    env.write("a", "22", age=1); env.run(1)
    env.write("a", "333", age=2); env.run(1.1)
    assert env.copy("a").read_text() == "333" and env.result == "ok"


def test_origen_vacio_no_borra(env):
    for i in range(25):
        env.write(f"{i}.txt")
    env.run()
    for p in env.src.iterdir():
        p.unlink()
    r = env.run(1)
    assert env.result == "error" and "vacia" in r.failed and len(list(env.copy(".").iterdir())) == 25


def test_origen_desaparecido_es_error_y_los_demas_siguen(env, tmp_path):
    env.write("a")
    env.config.sources.insert(0, {"path": str(tmp_path / "no"), "recursive": True, "dest": "no"})
    env.run()
    assert env.result == "error" and env.copy("a").exists()


def test_archivo_bloqueado_es_aviso_y_conserva_la_copia(env):
    import ctypes
    p = env.write("a", "1"); env.write("b"); env.run()
    env.write("a", "22", age=1); env.write("b", "22", age=1)
    k = ctypes.WinDLL("kernel32"); k.CreateFileW.restype = ctypes.c_void_p
    handle = k.CreateFileW(str(p), 0x80000000, 0, None, 3, 0, None)
    try:
        r = env.run(1)
    finally:
        k.CloseHandle(ctypes.c_void_p(handle))
    assert env.result == "avisos" and r.problems == [{"archivo": "a", "motivo": "lo esta usando otro programa"}]
    assert env.copy("a").read_text() == "1" and env.copy("b").read_text() == "22"
    assert not list(env.root.rglob("*" + be.TMP_SUFFIX))
    env.run(2)
    assert env.result == "ok" and env.copy("a").read_text() == "22"


def test_carpeta_ilegible_no_se_borra_de_la_copia(env, monkeypatch):
    env.write("priv/a"), env.write("b"), env.run()
    real = be.BackupEngine._list
    def fake(folder, **kw):
        if folder.endswith("src\\priv") and "copia" not in folder:
            raise PermissionError(13, "x", folder, 5)
        return real(folder, **kw)
    monkeypatch.setattr(be.BackupEngine, "_list", staticmethod(fake))
    env.run(1)
    assert env.result == "avisos" and env.copy("priv/a").exists()


def test_exclusiones(env):
    env.config.exclude_patterns = ["*.tmp", "node_modules"]
    env.write("a.TMP"), env.write("node_modules/x"), env.write("b")
    assert env.run().files == 1 and not env.copy("node_modules").exists()


def test_archivo_que_pasa_a_carpeta_y_al_reves(env):
    env.write("x", "archivo"), env.write("y/z", "dentro"), env.run()
    (env.src / "x").unlink(); (env.src / "y/z").unlink(); (env.src / "y").rmdir()
    env.write("x/n", "1"), env.write("y", "2"), env.run(1)
    assert env.result == "ok"
    assert env.copy("x/n").read_text() == "1" and env.copy("y").read_text() == "2"


def test_rutas_largas(env):
    deep = str(env.src) + "\\" + "\\".join(["carpeta_con_nombre_largo"] * 14)
    os.makedirs(long_path(deep))
    with open(long_path(deep + "\\a.txt"), "w") as f:
        f.write("1")
    env.write("b"); env.run()
    os.remove(long_path(deep + "\\a.txt")); env.run(1)
    assert env.result == "ok" and env.engine.reports[0].deleted == 1
    env.write("b"); env.run(24 * 60)
    assert env.result == "ok" and env.history().stamps() == []


def test_union_circular(env):
    env.write("a")
    subprocess.run(["cmd", "/c", "mklink", "/J", str(env.src / "bucle"), str(env.src)],
                   check=True, capture_output=True)
    assert env.run().files == 1 and env.result == "ok"


def test_base_de_datos_avisa_y_no_versiona(env):
    env.write("db/ibdata1", "1"), env.write("db/t.ibd", "1"), env.run()
    env.write("db/t.ibd", "22", age=1)
    r = env.run(1)
    assert r.notes and r.versions == 0 and r.changed == 1 and env.result == "ok"


def test_archivo_suelto_con_versiones(env, tmp_path):
    f = tmp_path / "uno.txt"; f.write_text("1")
    env.config.sources = []; env.config.add_source(str(f)); env.run()
    f.write_text("22"); r = env.run(1)
    assert (env.root / "uno.txt").read_text() == "22" and r.versions == 1
    h = env.history(); (stamp, *_), = h.versions("uno.txt", "")
    assert open(h.path_of(stamp, "uno.txt", "")).read() == "1"


def test_modo_completo_y_retencion(env):
    env.config.backup_type, env.config.max_backups = "full", 2
    p = env.write("a"); os.chmod(p, stat.S_IREAD)
    for h in range(4):
        env.run(h)
    names = sorted(os.listdir(env.root))
    assert len(names) == 2 and not any(n.endswith(".parcial") for n in names) and env.result == "ok"


def test_sin_espacio_no_toca_nada(env, monkeypatch):
    env.write("a", "1"); env.run(); env.write("a", "22", age=1)
    monkeypatch.setattr(be.shutil, "disk_usage", lambda p: type("U", (), {"free": 10})())
    env.run(1)
    assert env.result == "error" and "No cabe" in env.engine.message and env.copy("a").read_text() == "1"


def test_destinos_con_el_mismo_nombre():
    c = BackupConfig()
    c.sources = [{"path": "D:\\Fotos"}, {"path": "E:\\fotos"}, {"path": "X:\\_historial"}]
    c.assign_destinations()
    names = [s["dest"].lower() for s in c.sources]
    assert len(set(names)) == 3 and "_historial" not in names
    del c.sources[0]; c.assign_destinations()
    assert c.sources[0]["dest"] == "fotos (2)"


def test_config_corrupta_y_migracion(tmp_path):
    f = tmp_path / "c.json"; f.write_text("{mal")
    assert BackupConfig.load(str(f)).sources == []
    f.write_text('{"max_history_snapshots": 0, "sources": [{"path": "C:\\\\x"}]}')
    c = BackupConfig.load(str(f))
    assert c.history_enabled is False and c.sources[0]["dest"] == "x"


def test_bloqueador_de_apagado_crea_su_ventana():
    from shutdown_blocker import ShutdownBlocker
    b = ShutdownBlocker(); b.start()
    assert b._hwnd
    b.stop()


def test_mutex_entre_procesos():
    import sys
    from winutil import SingleInstance
    a = SingleInstance("prueba"); assert a.acquire()
    code = "from winutil import is_running;print(is_running('prueba'))"
    cwd = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    out = lambda: subprocess.run([sys.executable, "-c", code], cwd=cwd, capture_output=True, text=True).stdout.strip()
    assert out() == "True"; a.release(); assert out() == "False"


def test_archivo_que_otro_programa_mantiene_abierto_se_actualiza(env):
    """El listado de la carpeta no refleja lo escrito hasta que se cierra el archivo."""
    with open(env.src / "vivo.log", "ab", 0) as f:
        f.write(b"a" * 100)
        env.run()
        f.write(b"b" * 5000)
        r = env.run(2)
        assert (r.changed, env.copy("vivo.log").stat().st_size) == (1, 5100)


def test_base_de_datos_abierta_con_el_mismo_tamano_se_actualiza(env):
    p = env.write("datos.ibd", "a" * 100)
    with open(p, "r+b", 0) as f:
        env.run()
        f.write(b"b" * 100)
        assert env.run(2).changed == 1
        assert env.copy("datos.ibd").read_bytes() == b"b" * 100


def test_cambio_a_mitad_de_la_copia_se_recoge_en_la_siguiente(env, monkeypatch):
    """La copia no puede quedarse con la fecha nueva y el contenido viejo."""
    p = env.write("a.txt", "viejo")
    copy2 = be.shutil.copy2

    def slow_copy(src, dst):
        copy2(src, dst)
        p.write_text("nuevo")
        be.shutil.copystat(src, dst)

    monkeypatch.setattr(be.shutil, "copy2", slow_copy)
    env.run()
    monkeypatch.setattr(be.shutil, "copy2", copy2)
    assert env.run(2).changed == 1
    assert env.copy("a.txt").read_text() == "nuevo"
