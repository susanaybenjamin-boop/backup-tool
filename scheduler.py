"""Gestion del Task Scheduler de Windows para backup automatico."""

import ctypes
import getpass
import os
import subprocess
import sys
import tempfile

from constants import TASK_NAME, WATCHER_TASK_NAME


class TaskSchedulerManager:
    def __init__(self, logger=None):
        self.logger = logger

    def install_task(self, exe_path):
        """
        Instala la tarea programada con trigger hibrido.
        Retorna (exito: bool, mensaje: str).
        """
        xml_content = self._generate_task_xml(exe_path)

        # Escribir XML temporal
        tmp = tempfile.NamedTemporaryFile(
            mode="w", suffix=".xml", delete=False, encoding="utf-16"
        )
        try:
            tmp.write(xml_content)
            tmp.close()

            # Intentar crear con elevacion
            cmd = f'schtasks /Create /XML "{tmp.name}" /TN "{TASK_NAME}" /F'
            success, output = self._run_elevated(cmd)

            if success:
                msg = "Tarea programada instalada correctamente."
                if self.logger:
                    self.logger.info(msg)
                return True, msg
            else:
                msg = f"Error al instalar la tarea: {output}"
                if self.logger:
                    self.logger.error(msg)
                return False, msg
        finally:
            try:
                os.unlink(tmp.name)
            except OSError:
                pass

    def uninstall_task(self):
        """Elimina la tarea programada. Retorna (exito, mensaje)."""
        cmd = f'schtasks /Delete /TN "{TASK_NAME}" /F'
        success, output = self._run_elevated(cmd)

        if success:
            msg = "Tarea programada eliminada correctamente."
            if self.logger:
                self.logger.info(msg)
            return True, msg
        else:
            msg = f"Error al eliminar la tarea: {output}"
            if self.logger:
                self.logger.error(msg)
            return False, msg

    def is_task_installed(self):
        """Verifica si la tarea existe en el Task Scheduler."""
        try:
            result = subprocess.run(
                ["schtasks", "/Query", "/TN", TASK_NAME],
                capture_output=True,
                text=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            return result.returncode == 0
        except Exception:
            return False

    # ------------------------------------------------------------------ #
    # Tarea del Watcher (inicio de sesión)                                 #
    # ------------------------------------------------------------------ #

    def install_watcher_task(self, exe_path):
        """Instala la tarea de inicio automático del watcher. Retorna (exito, mensaje)."""
        xml_content = self._generate_watcher_task_xml(exe_path)
        tmp = tempfile.NamedTemporaryFile(
            mode="w", suffix=".xml", delete=False, encoding="utf-16"
        )
        try:
            tmp.write(xml_content)
            tmp.close()
            cmd = f'schtasks /Create /XML "{tmp.name}" /TN "{WATCHER_TASK_NAME}" /F'
            success, output = self._run_elevated(cmd)
            if success:
                msg = "Tarea de vigilancia instalada correctamente."
                if self.logger:
                    self.logger.info(msg)
                return True, msg
            else:
                msg = f"Error al instalar la tarea del watcher: {output}"
                if self.logger:
                    self.logger.error(msg)
                return False, msg
        finally:
            try:
                os.unlink(tmp.name)
            except OSError:
                pass

    def uninstall_watcher_task(self):
        """Elimina la tarea de inicio del watcher. Retorna (exito, mensaje)."""
        cmd = f'schtasks /Delete /TN "{WATCHER_TASK_NAME}" /F'
        success, output = self._run_elevated(cmd)
        if success:
            msg = "Tarea de vigilancia eliminada correctamente."
            if self.logger:
                self.logger.info(msg)
            return True, msg
        else:
            msg = f"Error al eliminar la tarea del watcher: {output}"
            if self.logger:
                self.logger.error(msg)
            return False, msg

    def is_watcher_task_installed(self):
        """Verifica si la tarea del watcher existe en el Task Scheduler."""
        try:
            result = subprocess.run(
                ["schtasks", "/Query", "/TN", WATCHER_TASK_NAME],
                capture_output=True,
                text=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            return result.returncode == 0
        except Exception:
            return False

    def _generate_watcher_task_xml(self, exe_path):
        """Genera el XML de la tarea del watcher con trigger de inicio de sesión."""
        try:
            result = subprocess.run(
                ["whoami"], capture_output=True, text=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            full_username = result.stdout.strip()
        except Exception:
            full_username = getpass.getuser()

        return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>BackupTool - Vigilante de cambios en tiempo real</Description>
    <Author>{full_username}</Author>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>{full_username}</UserId>
      <Delay>PT30S</Delay>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{full_username}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{exe_path}</Command>
      <WorkingDirectory>{os.path.dirname(exe_path) if os.path.isabs(exe_path) else ""}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>"""

    def _generate_task_xml(self, exe_path):
        """Genera el XML de la tarea con triggers hibridos."""
        username = getpass.getuser()
        # Construir el SID/nombre completo del usuario
        try:
            result = subprocess.run(
                ["whoami"], capture_output=True, text=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            full_username = result.stdout.strip()
        except Exception:
            full_username = username

        return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>BackupTool - Backup automatico al conectar SSD externo</Description>
    <Author>{full_username}</Author>
  </RegistrationInfo>
  <Triggers>
    <EventTrigger>
      <Enabled>true</Enabled>
      <Subscription>&lt;QueryList&gt;&lt;Query Id="0" Path="Microsoft-Windows-DeviceSetupManager/Admin"&gt;&lt;Select Path="Microsoft-Windows-DeviceSetupManager/Admin"&gt;*[System[Provider[@Name='Microsoft-Windows-DeviceSetupManager'] and EventID=112]]&lt;/Select&gt;&lt;/Query&gt;&lt;/QueryList&gt;</Subscription>
      <Delay>PT15S</Delay>
    </EventTrigger>
    <CalendarTrigger>
      <Enabled>true</Enabled>
      <StartBoundary>2026-01-01T00:00:00</StartBoundary>
      <Repetition>
        <Interval>PT5M</Interval>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
      <ScheduleByDay>
        <DaysInterval>1</DaysInterval>
      </ScheduleByDay>
    </CalendarTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{full_username}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>true</Hidden>
    <ExecutionTimeLimit>PT2H</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{exe_path}</Command>
      <WorkingDirectory>{os.path.dirname(exe_path)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>"""

    def _run_elevated(self, cmd):
        """Ejecuta un comando con elevacion UAC si es necesario."""
        # Primero intentar sin elevacion
        try:
            result = subprocess.run(
                cmd,
                shell=True,
                capture_output=True,
                text=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            if result.returncode == 0:
                return True, result.stdout
        except Exception:
            pass

        # Si falla, intentar con elevacion UAC
        try:
            # Crear un script batch temporal para capturar la salida
            batch = tempfile.NamedTemporaryFile(
                mode="w", suffix=".bat", delete=False, encoding="utf-8"
            )
            result_file = batch.name + ".result"
            batch.write(f'@echo off\n{cmd} > "{result_file}" 2>&1\necho %ERRORLEVEL% >> "{result_file}"\n')
            batch.close()

            # Ejecutar con elevacion
            ret = ctypes.windll.shell32.ShellExecuteW(
                None, "runas", "cmd.exe", f'/c "{batch.name}"', None, 0  # SW_HIDE
            )

            if ret > 32:
                # Esperar a que el batch termine
                import time
                for _ in range(30):
                    time.sleep(1)
                    if os.path.exists(result_file):
                        try:
                            with open(result_file, "r") as f:
                                content = f.read().strip()
                            lines = content.split("\n")
                            exit_code = int(lines[-1]) if lines else 1
                            output = "\n".join(lines[:-1])
                            os.unlink(result_file)
                            os.unlink(batch.name)
                            return exit_code == 0, output
                        except (ValueError, OSError):
                            continue

                # Timeout - el archivo result no apareció: la tarea falló o fue cancelada
                try:
                    os.unlink(batch.name)
                except OSError:
                    pass
                return False, "Tiempo de espera agotado. La tarea puede haber sido cancelada."
            else:
                os.unlink(batch.name)
                return False, "El usuario cancelo la elevacion UAC."
        except Exception as e:
            return False, f"Error al ejecutar con elevacion: {e}"
