[CmdletBinding()]
param([string] $Python = 'python.exe')

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $repo
$build = Join-Path $repo 'artifacts/forever-roster-installer-build'
$dist = Join-Path $repo 'artifacts/forever-roster-installer'
[void][IO.Directory]::CreateDirectory($build)
[void][IO.Directory]::CreateDirectory($dist)
$options = @(
    '--noconfirm', '--onefile', '--windowed', '--name', 'ForeverRosterExportSetup',
    '--paths', $repo, '--add-data', ((Join-Path $repo 'wow_addon/ForeverRosterExport') + ':wow_addon/ForeverRosterExport'),
    '--add-data', ((Join-Path $repo 'wow_addon/GuildSyncForever') + ':wow_addon/GuildSyncForever'),
    '--add-data', ((Join-Path $repo 'wow_addon/GuildSyncRetail') + ':wow_addon/GuildSyncRetail'),
    '--workpath', $build, '--specpath', $build, '--distpath', $dist,
    (Join-Path $repo 'companion_app/windows_installer.py')
)
& $Python -m PyInstaller @options
if($LASTEXITCODE -ne 0){exit $LASTEXITCODE}
Get-FileHash -LiteralPath (Join-Path $dist 'ForeverRosterExportSetup.exe') -Algorithm SHA256
