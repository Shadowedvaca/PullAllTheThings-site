[CmdletBinding()]
param([string] $Executable = 'artifacts/forever-roster-installer/ForeverRosterExportSetup.exe')

$ErrorActionPreference = 'Stop'
$exe = (Resolve-Path -LiteralPath $Executable).ProviderPath
$scratch = Join-Path ([IO.Path]::GetTempPath()) ('patt-roster-installer-' + [guid]::NewGuid())
$game = Join-Path $scratch 'WoW/_forever_'
$account = Join-Path $game 'WTF/Account/Synthetic Account'
$saved = Join-Path $account 'SavedVariables'
$config = Join-Path $scratch 'settings.json'
$output = Join-Path $scratch 'forever-roster-latest.json'
[void][IO.Directory]::CreateDirectory($saved)
$settings = @{game=$game;account=$account;guild='Example Guild';region='us';ruleset='normal'}
$fixture = 'ForeverRosterExportDB = {lastExport = {version=1,guildName="Example Guild",exportTime=1785600000,rosterSource="roster_event",reportedMembers=2,characters={{name="Example One"},{name="Example Two"}}}}'
[IO.File]::WriteAllText((Join-Path $saved 'ForeverRosterExport.lua'),$fixture)
$installation = [guid]::NewGuid().ToString('N')
$settings.upload_device = @{
    url='https://uploads.pullallthethings.com/api/guild-sync/forever-upload'
    installation_id=$installation; scope_key='fixture'; guild_name='Example Guild'; region='us'; ruleset='pve'
}
[IO.File]::WriteAllText($config,($settings | ConvertTo-Json -Depth 3 -Compress))
$watcher = $null
$log = Join-Path $scratch 'watcher.log'
$env:PATT_SMOKE_UPLOAD_DEVICE = $installation
try {
    # Leave the notes file absent so the paired executable never uses the network.
    @'
import os
from companion_app.forever_pairing import device_target, save_secret
device = os.environ["PATT_SMOKE_UPLOAD_DEVICE"]
url = "https://uploads.pullallthethings.com/api/guild-sync/forever-upload"
save_secret(device_target(url, device), {"key": device + "." + "a" * 43, "auth": None})
'@ | python -
    if ($LASTEXITCODE -ne 0) { throw 'The synthetic Windows upload credential could not be saved.' }
    $watcher = Start-Process -FilePath $exe -ArgumentList ('--watch "'+$config+'"') -WorkingDirectory $scratch -WindowStyle Hidden -PassThru
    $deadline = [DateTime]::UtcNow.AddSeconds(30)
    $watcherReady = $false
    while ([DateTime]::UtcNow -lt $deadline) {
        $watcher.Refresh()
        if ($watcher.HasExited) { throw 'The bundled companion exited during startup.' }
        if (Test-Path -LiteralPath $log) {
            $watcherReady = (Get-Content -LiteralPath $log -Raw) -match 'website receipt \(FileNotFoundError\)'
        }
        if ((Test-Path -LiteralPath $output) -and $watcherReady) { break }
        Start-Sleep -Milliseconds 250
    }
    if (-not $watcherReady) { throw 'The bundled companion did not start its paired watcher from the Windows vault.' }
    if (-not (Test-Path -LiteralPath $output)) { throw 'The bundled companion did not produce JSON.' }
    $json = Get-Content -LiteralPath $output -Raw | ConvertFrom-Json
    if($json.schema_version -ne 2 -or $json.characters.Count -ne 2 -or $json.snapshot.partial -or
       @($json.characters | Where-Object {$_.member_note.status -ne 'withheld'}).Count){
        throw 'The bundled companion wrote unexpected JSON.'
    }
    'The bundled Windows executable loaded a Windows vault credential and converted synthetic SavedVariables to complete JSON.'
} finally {
    if ($watcher) { $watcher.Refresh() }
    if ($watcher -and -not $watcher.HasExited) {
        $children = @(Get-CimInstance Win32_Process -Filter "ParentProcessId = $($watcher.Id)" | Where-Object {$_.ExecutablePath -eq $exe})
        foreach($child in $children){Stop-Process -Id $child.ProcessId -ErrorAction SilentlyContinue}
        [void]$watcher.WaitForExit(5000)
        if(-not $watcher.HasExited){$watcher.Kill()}
    }
    @'
import os
from companion_app.forever_pairing import delete_secret, device_target
url = "https://uploads.pullallthethings.com/api/guild-sync/forever-upload"
delete_secret(device_target(url, os.environ["PATT_SMOKE_UPLOAD_DEVICE"]))
'@ | python -
    $credentialCleanup = $LASTEXITCODE
    Remove-Item Env:PATT_SMOKE_UPLOAD_DEVICE -ErrorAction SilentlyContinue
    $resolved = (Resolve-Path -LiteralPath $scratch).ProviderPath
    $tempRoot = (Resolve-Path -LiteralPath ([IO.Path]::GetTempPath())).ProviderPath.TrimEnd([char]92)
    if((Split-Path -Parent $resolved) -eq $tempRoot -and (Split-Path -Leaf $resolved).StartsWith('patt-roster-installer-')){
        Remove-Item -LiteralPath $resolved -Recurse
    }
    if ($credentialCleanup -ne 0) { throw 'Could not remove the synthetic Windows upload credential.' }
}
