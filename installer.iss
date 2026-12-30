; Inno Setup Script para BackupTool. Usar build.ps1, que pasa la version de version.py.

#ifndef MyAppVersion
  #error Compila con build.ps1: hace falta /DMyAppVersion=x.y.z
#endif
; TestBuild: instalador de pruebas que convive con el real sin tocar sus tareas.
#ifdef TestBuild
  #define MyAppName "BackupToolPrueba"
  #define MyAppGuid "7D0C1F52-3B7E-4C55-9E0B-6B1F6E1D2A99"
#else
  #define MyAppName "BackupTool"
  #define MyAppGuid "A1B2C3D4-E5F6-7890-ABCD-EF1234567890"
#endif

[Setup]
AppId={{{#MyAppGuid}}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher=BackupTool
VersionInfoVersion={#MyAppVersion}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
OutputDir=installer_output
OutputBaseFilename={#MyAppName}_Setup_{#MyAppVersion}
SetupIconFile=app.ico
UninstallDisplayIcon={app}\BackupConfig.exe
UninstallDisplayName={#MyAppName}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=no
UsedUserAreasWarning=no
#ifdef TestBuild
PrivilegesRequired=lowest
#else
; Siempre en Archivos de programa: el actualizador corre como SYSTEM y sus archivos no deben
; estar donde pueda escribir cualquier programa sin permisos.
PrivilegesRequired=admin
#endif
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "spanish"; MessagesFile: "compiler:Languages\Spanish.isl"

[Tasks]
Name: "desktopicon"; Description: "Crear acceso directo en el Escritorio"

[InstallDelete]
; Restos de la version anterior (la 1.0 arrastraba numpy y otras librerias sin usar)
Type: filesandordirs; Name: "{app}\_internal"
#ifndef TestBuild
; Accesos directos de la 1.0, que tenian otros nombres o estaban en otro escritorio
Type: files; Name: "{userdesktop}\BackupTool.lnk"
Type: files; Name: "{group}\BackupTool Configuracion.lnk"
Type: files; Name: "{group}\BackupTool Watcher.lnk"
Type: files; Name: "{group}\Desinstalar BackupTool.lnk"
#endif

[Files]
Source: "dist\BackupTool\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\BackupConfig.exe"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\BackupConfig.exe"; Tasks: desktopicon

[Run]
#ifndef TestBuild
; La tarea de la 1.0 lanzaba una copia cada 5 minutos ademas del vigilante
Filename: "{sys}\schtasks.exe"; Parameters: "/Delete /TN ""BackupTool_AutoBackup"" /F"; Flags: runhidden
; Actualizacion silenciosa: el vigilante arranca en la sesion del usuario y reabre la aplicacion
Filename: "{sys}\schtasks.exe"; Parameters: "/Run /TN ""BackupTool_Watcher"""; Flags: runhidden; Check: WizardSilent
#endif
Filename: "{app}\BackupConfig.exe"; Description: "Abrir {#MyAppName}"; Flags: nowait postinstall skipifsilent

#ifndef TestBuild
[UninstallRun]
Filename: "{sys}\schtasks.exe"; Parameters: "/Delete /TN ""BackupTool_AutoBackup"" /F"; Flags: runhidden; RunOnceId: "t1"
Filename: "{sys}\schtasks.exe"; Parameters: "/Delete /TN ""BackupTool_Watcher"" /F"; Flags: runhidden; RunOnceId: "t2"
Filename: "{sys}\schtasks.exe"; Parameters: "/Delete /TN ""BackupTool_Updater"" /F"; Flags: runhidden; RunOnceId: "t3"
#endif

[UninstallDelete]
Type: filesandordirs; Name: "{app}\updates"

[Code]
{ Cierra solo los programas de ESTA carpeta y espera a que mueran: con uno abierto, Windows
  no deja reemplazar los archivos y la instalacion quedaria a medias. }
procedure ClosePrograms();
var
  Code: Integer;
  Dir, Script: String;
begin
  Dir := ExpandConstant('{app}');
  StringChangeEx(Dir, '''', '''''', True);
  Script := '$d=''' + Dir + '''; $n=''BackupConfig'',''BackupEngine'',''BackupWatcher'',''BackupUpdater''; ' +
    'for($i=0;$i -lt 40;$i++){ $p=@(Get-CimInstance Win32_Process | Where-Object { $e=$_.ExecutablePath; ' +
    '$e -and ($n | Where-Object { $e -eq (Join-Path $d ($_+''.exe'')) }) }); if(!$p){exit 0}; ' +
    '$p | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; ' +
    'Start-Sleep -Milliseconds 500 }; exit 1';
  Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
    '-NoProfile -NonInteractive -ExecutionPolicy Bypass -Command "' + Script + '"', '', SW_HIDE,
    ewWaitUntilTerminated, Code);
  Log('Cerrar programas: codigo ' + IntToStr(Code));
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  ClosePrograms();
  Result := '';
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
    ClosePrograms();
#ifndef TestBuild
  if (CurUninstallStep = usPostUninstall) and not UninstallSilent then
    if MsgBox('¿Eliminar tambien la configuracion y los registros de BackupTool?'#13#13 +
              'Tus copias de seguridad no se tocan.', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
      DelTree(ExpandConstant('{userappdata}\BackupTool'), True, True, True);
#endif
end;
