import functools
import hashlib
import http.server
import threading

import pytest

import permissions
import updater
from watcher import ChangeHandler, Schedule


def release(tag="v2.1.0", name="BackupTool_Setup_2.1.0.exe", digest="sha256:ab", url=None):
    return {"tag_name": tag, "assets": [{"name": name, "digest": digest, "size": 3,
            "browser_download_url": url or updater.ASSET_PREFIX + tag + "/" + name}]}


def test_versiones_numericas():
    assert updater.version_key("0.1.10") > updater.version_key("0.1.9")
    assert updater.version_key("2.0") == updater.version_key("2.0.0")


@pytest.mark.parametrize("data,state", [
    (release(), "new"), (release("v2.0.0"), "current"), (release("v1.9.9"), "current"),
    (release(digest=None), "failed"), (release(url="https://malo.example/x.exe"), "failed"),
    (release(name="otra.exe"), "failed"), (release(name="BackupTool_Setup_9.9.exe"), "failed"), ({}, "failed")])
def test_estados_de_la_comprobacion(data, state):
    assert updater.parse_release(data, "2.0.0").state == state


@pytest.fixture
def server(tmp_path):
    (tmp_path / "s").mkdir(); (tmp_path / "s/x.exe").write_bytes(b"instalador")
    h = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(tmp_path / "s"))
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), h)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{s.server_port}/x.exe"
    s.shutdown()


def test_descarga_verificada(server, tmp_path):
    good = hashlib.sha256(b"instalador").hexdigest()
    info = updater.CheckResult("new", "2.1.0", server, good, 10)
    out = updater.download(info, str(tmp_path / "u"), lambda d, t: None)
    assert open(out, "rb").read() == b"instalador"
    info.version, info.sha256 = "2.2.0", "0" * 64
    with pytest.raises(ValueError):
        updater.download(info, str(tmp_path / "u"), lambda d, t: None)
    assert [p.name for p in (tmp_path / "u").iterdir()] == ["BackupTool_Setup_2.1.0.exe"]


def test_conserva_tres_instaladores(tmp_path):
    for v in ("2.0.9", "2.0.10", "2.0.8", "2.1.0"):
        (tmp_path / f"BackupTool_Setup_{v}.exe").touch()
    updater.prune_installers(str(tmp_path), str(tmp_path / "BackupTool_Setup_2.1.0.exe"))
    assert sorted(p.name[17:-4] for p in tmp_path.iterdir()) == ["2.0.10", "2.0.9", "2.1.0"]


def test_no_actualiza_en_desarrollo():
    import logging
    assert updater.run_update(logging.getLogger("t")) is False


def test_calendario():
    s = Schedule(0, 30, 300)
    assert s.due(59) is None and s.due(60) == "full"
    t = s.started(); s.finished(100, True, True, t)
    s.change("A", 110)
    assert s.due(141) is None                      # intervalo minimo entre copias
    assert s.due(400) == {"A"}
    t = s.started(); s.change("B", 410); s.finished(420, False, False, t)
    assert set(s.pending) == {"A", "B"}                 # fallida: no se pierde nada
    for x in range(720, 1100, 10):
        s.change("B", x)
    assert s.due(1095) == {"A", "B"}               # cambios sin parar: no espera para siempre


def test_filtro_de_cambios():
    h = ChangeHandler(lambda: None, ["node_modules"])
    assert h.ignored("C:\\p\\node_modules\\a.js") and h.ignored("C:\\p\\~$x.docx") and h.ignored("C:\\p\\a.LOG")
    assert not h.ignored("C:\\p\\.env") and not h.ignored("C:\\p\\a.txt")


def test_windows_acepta_las_tareas_y_los_permisos():
    """Solo valida (TASK_VALIDATE_ONLY): no registra nada en el equipo."""
    sid = permissions.current_sid()
    script = permissions.register_script(permissions.our_tasks(sid), sid, validate_only=True)
    sddl = f"D:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;FRFX;;;{sid})"
    assert sddl in permissions.register_script(permissions.our_tasks(sid), sid)
    script += f"\n$null=New-Object Security.AccessControl.RawSecurityDescriptor '{sddl}'"
    code, err = permissions.run_powershell(script)
    assert code == 0, err
    code, _ = permissions.run_powershell(script.replace("RegisterTask('BackupTool_Watcher',$x", "RegisterTask('x','<mal/>'"))
    assert code != 0


def test_sid_malicioso():
    with pytest.raises(ValueError):
        permissions.register_script([], "S-1-5-18');calc;('")
