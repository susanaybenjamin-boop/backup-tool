"""Permisos de Windows, pedidos una sola vez.

Con un unico aviso de administrador se registran dos tareas:
  - BackupTool_Watcher: abre el vigilante al iniciar sesion, con permisos normales.
  - BackupTool_Updater: instala actualizaciones como SYSTEM.
El usuario queda autorizado a EJECUTARLAS, no a modificarlas. El actualizador no acepta
rutas ni direcciones, asi que poder lanzarlo no permite instalar otra cosa.
"""

import base64
import csv
import ctypes
import ctypes.wintypes as wt
import os
import re
import subprocess
from xml.sax.saxutils import escape

from constants import APP_DIR, FROZEN, OLD_TASK_NAME, UPDATER_TASK_NAME, WATCHER_TASK_NAME
from winutil import NO_WINDOW

SYSTEM32 = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
SCHTASKS = os.path.join(SYSTEM32, "schtasks.exe")
POWERSHELL = os.path.join(SYSTEM32, "WindowsPowerShell", "v1.0", "powershell.exe")
WATCHER_EXE = os.path.join(APP_DIR, "BackupWatcher.exe")
UPDATER_EXE = os.path.join(APP_DIR, "BackupUpdater.exe")
SID_RE = re.compile(r"S-1-\d+(-\d+)+")


def _run(args):
    return subprocess.run(args, capture_output=True, creationflags=NO_WINDOW)


def _task_points_to(name, exe):
    r = _run([SCHTASKS, "/Query", "/TN", name, "/XML"])
    if r.returncode:
        return False
    for encoding in ("utf-16", "oem", "utf-8"):
        try:
            if escape(exe).lower() in r.stdout.decode(encoding).lower():
                return True
        except UnicodeError:
            pass
    return False


def granted():
    """True si las dos tareas existen y apuntan a esta instalacion."""
    return (_task_points_to(WATCHER_TASK_NAME, WATCHER_EXE)
            and _task_points_to(UPDATER_TASK_NAME, UPDATER_EXE))


def can_request():
    """Solo tiene sentido desde la aplicacion instalada, no desde el codigo."""
    return FROZEN and os.path.exists(UPDATER_EXE)


def current_sid():
    out = _run([os.path.join(SYSTEM32, "whoami.exe"), "/user", "/fo", "csv", "/nh"]).stdout
    return next(csv.reader([out.decode("oem").strip()]))[1]


def run_task(name):
    return _run([SCHTASKS, "/Run", "/TN", name]).returncode == 0


class _ShellExecuteInfo(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("fMask", wt.ULONG), ("hwnd", wt.HWND),
                ("lpVerb", wt.LPCWSTR), ("lpFile", wt.LPCWSTR), ("lpParameters", wt.LPCWSTR),
                ("lpDirectory", wt.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", wt.HINSTANCE),
                ("lpIDList", ctypes.c_void_p), ("lpClass", wt.LPCWSTR), ("hkeyClass", wt.HKEY),
                ("dwHotKey", wt.DWORD), ("hIcon", wt.HANDLE), ("hProcess", wt.HANDLE)]


def request(hwnd=None):
    """Pide permiso con el aviso de Windows y espera. Retorna 'ok', 'denied' o 'error'."""
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32")
    info = _ShellExecuteInfo(cbSize=ctypes.sizeof(_ShellExecuteInfo), fMask=0x40, hwnd=hwnd,
                             lpVerb="runas", lpFile=UPDATER_EXE,
                             lpParameters=f"--setup {current_sid()}", nShow=0)
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        return "denied" if ctypes.get_last_error() == 1223 else "error"
    kernel32.WaitForSingleObject(wt.HANDLE(info.hProcess), 120_000)
    kernel32.CloseHandle(wt.HANDLE(info.hProcess))
    return "ok" if granted() else "error"


# ---------------------------------------------------------------------- #
# Parte con permisos de administrador (BackupUpdater.exe --setup)          #
# ---------------------------------------------------------------------- #

def task_xml(description, principal, exe, args="", trigger="", limit="PT0S"):
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>{escape(description)}</Description></RegistrationInfo>
  <Triggers>{trigger}</Triggers>
  <Principals><Principal id="Author">{principal}</Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <ExecutionTimeLimit>{limit}</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author"><Exec>
    <Command>{escape(exe)}</Command><Arguments>{escape(args)}</Arguments>
    <WorkingDirectory>{escape(os.path.dirname(exe))}</WorkingDirectory>
  </Exec></Actions>
</Task>"""


def user_principal(sid):
    return (f"<UserId>{sid}</UserId><LogonType>InteractiveToken</LogonType>"
            "<RunLevel>LeastPrivilege</RunLevel>")


SYSTEM_PRINCIPAL = "<UserId>S-1-5-18</UserId><RunLevel>HighestAvailable</RunLevel>"


def register_script(tasks, sid, validate_only=False):
    """PowerShell que registra las tareas y autoriza a 'sid' solo a verlas y ejecutarlas."""
    if not SID_RE.fullmatch(sid):
        raise ValueError("SID no valido")
    sddl = f"D:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;FRFX;;;{sid})"
    lines = ["$ErrorActionPreference='Stop'",
             "$s=New-Object -ComObject Schedule.Service; $s.Connect(); $f=$s.GetFolder('\\')"]
    for name, xml, logon in tasks:
        data = base64.b64encode(xml.encode("utf-16-le")).decode()
        lines.append(f"$x=[Text.Encoding]::Unicode.GetString([Convert]::FromBase64String('{data}'))")
        lines.append(f"$t=$f.RegisterTask('{name}',$x,{1 if validate_only else 6},$null,$null,{logon},$null)")
        if not validate_only:
            lines.append(f"$t.SetSecurityDescriptor('{sddl}',0)")
    return "\n".join(lines)


def run_powershell(script):
    encoded = base64.b64encode(script.encode("utf-16-le")).decode()
    r = _run([POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
              "-EncodedCommand", encoded])
    return r.returncode, r.stderr.decode("oem", "replace")


def our_tasks(sid):
    trigger = f"<LogonTrigger><Enabled>true</Enabled><UserId>{sid}</UserId><Delay>PT30S</Delay></LogonTrigger>"
    return [
        (WATCHER_TASK_NAME, task_xml("BackupTool - vigilante de cambios", user_principal(sid),
                                     WATCHER_EXE, trigger=trigger), 3),
        (UPDATER_TASK_NAME, task_xml("BackupTool - actualizaciones", SYSTEM_PRINCIPAL,
                                     UPDATER_EXE, "--update", limit="PT2H"), 5),
    ]


def setup(sid, logger):
    """Registra las tareas. Se ejecuta ya como administrador."""
    code, err = run_powershell(register_script(our_tasks(sid), sid))
    if code:
        logger.error(f"No se pudieron registrar las tareas: {err}")
        return False
    _run([SCHTASKS, "/Delete", "/TN", OLD_TASK_NAME, "/F"])
    logger.info("Permisos concedidos: tareas registradas.")
    return True
