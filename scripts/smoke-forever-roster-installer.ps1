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
[IO.File]::WriteAllText($config,($settings | ConvertTo-Json -Compress))
$fixture = 'ForeverRosterExportDB = {lastExport = {version=1,guildName="Example Guild",exportTime=1785600000,rosterSource="roster_event",reportedMembers=2,characters={{name="Example One"},{name="Example Two"}}}}'
[IO.File]::WriteAllText((Join-Path $saved 'ForeverRosterExport.lua'),$fixture)
$watcher = Start-Process -FilePath $exe -ArgumentList ('--watch "'+$config+'"') -WorkingDirectory $scratch -WindowStyle Hidden -PassThru
try {
    $deadline = [DateTime]::UtcNow.AddSeconds(25)
    while(-not (Test-Path -LiteralPath $output) -and [DateTime]::UtcNow -lt $deadline){
        $watcher.Refresh()
        if($watcher.HasExited){throw 'The bundled companion exited before producing JSON.'}
        Start-Sleep -Milliseconds 250
    }
    if(-not (Test-Path -LiteralPath $output)){throw 'The bundled companion did not produce JSON.'}
    $json = Get-Content -LiteralPath $output -Raw | ConvertFrom-Json
    if($json.schema_version -ne 2 -or $json.characters.Count -ne 2 -or $json.snapshot.partial -or
       @($json.characters | Where-Object {$_.member_note.status -ne 'withheld'}).Count){
        throw 'The bundled companion wrote unexpected JSON.'
    }
    'The bundled Windows executable converted synthetic SavedVariables to complete JSON.'
} finally {
    $watcher.Refresh()
    if(-not $watcher.HasExited){
        $children = @(Get-CimInstance Win32_Process -Filter "ParentProcessId = $($watcher.Id)" | Where-Object {$_.ExecutablePath -eq $exe})
        foreach($child in $children){Stop-Process -Id $child.ProcessId -ErrorAction SilentlyContinue}
        [void]$watcher.WaitForExit(5000)
        if(-not $watcher.HasExited){$watcher.Kill()}
    }
    $resolved = (Resolve-Path -LiteralPath $scratch).ProviderPath
    $tempRoot = (Resolve-Path -LiteralPath ([IO.Path]::GetTempPath())).ProviderPath.TrimEnd([char]92)
    if((Split-Path -Parent $resolved) -eq $tempRoot -and (Split-Path -Leaf $resolved).StartsWith('patt-roster-installer-')){
        Remove-Item -LiteralPath $resolved -Recurse
    }
}
