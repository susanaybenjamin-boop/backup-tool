# Compila los programas y el instalador. La version sale de version.py.
#   .\build.ps1           instalador real en installer_output\
#   .\build.ps1 -Test     instalador de pruebas, que convive con el instalado
param([switch]$Test, [switch]$SkipPrograms)
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$version = [regex]::Match((Get-Content version.py -Raw), '"([\d.]+)"').Groups[1].Value
if (-not $SkipPrograms) {
    python -m PyInstaller -y --log-level ERROR build.spec
    if ($LASTEXITCODE) { throw 'PyInstaller ha fallado' }
}
$iss = @("/DMyAppVersion=$version", '/Qp')
if ($Test) { $iss += '/DTestBuild' }
& "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe" @iss installer.iss
if ($LASTEXITCODE) { throw 'Inno Setup ha fallado' }
$name = if ($Test) { 'BackupToolPrueba' } else { 'BackupTool' }
Get-Item "installer_output\${name}_Setup_$version.exe" | Select-Object Name, Length
