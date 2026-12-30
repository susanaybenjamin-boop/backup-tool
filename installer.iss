; Inno Setup Script para BackupTool
; Genera un instalador Windows (.exe)

#define MyAppName "BackupTool"
#define MyAppVersion "1.0.0"
#define MyAppPublisher "BackupTool"
#define MyAppExeName "BackupConfig.exe"
#define MyAppEngineExe "BackupEngine.exe"
#define MyAppWatcherExe "BackupWatcher.exe"

[Setup]
AppId={{A1B2C3D4-E5F6-7890-ABCD-EF1234567890}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
OutputDir=installer_output
OutputBaseFilename=BackupTool_Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
UninstallDisplayName={#MyAppName}
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "spanish"; MessagesFile: "compiler:Languages\Spanish.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Crear acceso directo en el Escritorio"; GroupDescription: "Iconos adicionales:"
Name: "startupentry"; Description: "No aplica (usa Task Scheduler)"; Flags: unchecked

[Files]
; Copiar todo el contenido de dist\BackupTool\ al directorio de instalacion
Source: "dist\BackupTool\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
; Menu Inicio
Name: "{group}\BackupTool Configuracion"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\Desinstalar BackupTool"; Filename: "{uninstallexe}"
; Escritorio (opcional)
Name: "{userdesktop}\BackupTool"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
; Ejecutar la GUI de configuracion al finalizar la instalacion
Filename: "{app}\{#MyAppExeName}"; Description: "Abrir BackupTool para configurar"; Flags: nowait postinstall skipifsilent

[Icons]
; Menu Inicio — Watcher
Name: "{group}\BackupTool Watcher"; Filename: "{app}\{#MyAppWatcherExe}"

[UninstallRun]
; Desinstalar tareas programadas antes de desinstalar
Filename: "schtasks"; Parameters: "/Delete /TN ""BackupTool_AutoBackup"" /F"; Flags: runhidden
Filename: "schtasks"; Parameters: "/Delete /TN ""BackupTool_Watcher"" /F"; Flags: runhidden

[Code]
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then
  begin
    // Preguntar si quiere eliminar configuracion y logs
    if MsgBox('Desea eliminar tambien la configuracion y los logs de BackupTool?'#13#13 +
              'Se encuentran en: ' + ExpandConstant('{userappdata}\BackupTool'),
              mbConfirmation, MB_YESNO) = IDYES then
    begin
      DelTree(ExpandConstant('{userappdata}\BackupTool'), True, True, True);
    end;
  end;
end;
