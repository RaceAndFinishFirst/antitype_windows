# Cuts the app off from the network and reports whether it tried to use it.
#   network-guard.ps1 -Start -Python <python.exe>   before the tests
#   network-guard.ps1 -Check                        after them; fails on any attempt
#
# This sees what run_app.py cannot: native libraries such as Whisper's, and the
# PowerShell that runs the Windows voice. It changes this machine's firewall and
# audit settings, so it only runs on GitHub's disposable machines.
param([switch]$Start, [switch]$Check, [string]$Python)
$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true') { throw 'Only for GitHub-hosted machines: this changes firewall settings.' }
$since = Join-Path $env:RUNNER_TEMP 'network-guard-since.txt'

# Windows records every connection that a program makes (5156) or is refused (5157).
function Get-OutsideConnections([datetime]$After) {
    $filter = @{ LogName = 'Security'; Id = 5156, 5157; StartTime = $After }
    foreach ($entry in @(Get-WinEvent -FilterHashtable $filter -ErrorAction SilentlyContinue)) {
        $data = @{}
        foreach ($item in ([xml]$entry.ToXml()).Event.EventData.Data) { $data[$item.Name] = $item.'#text' }
        $program = Split-Path -Leaf $data.Application
        $outbound = $data.Direction -eq '%%14593'
        $local = $data.DestAddress -match '^127\.' -or $data.DestAddress -eq '::1'
        if ($outbound -and -not $local -and $program -in 'python.exe', 'powershell.exe') {
            "$program -> $($data.DestAddress):$($data.DestPort)"
        }
    }
}

if ($Start) {
    # By GUID, because the name depends on the Windows language.
    auditpol /set /subcategory:'{0CCE9226-69AE-11D9-BED3-505054503030}' /success:enable /failure:enable | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Could not switch on connection auditing.' }
    # The log must hold the whole run, or an early attempt could be overwritten.
    wevtutil sl Security /ms:1073741824
    if ($LASTEXITCODE -ne 0) { throw 'Could not enlarge the security log.' }
    Set-NetFirewallProfile -All -Enabled True
    $powershell = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
    $chrome = "$env:ProgramFiles\Google\Chrome\Application\chrome.exe"
    foreach ($program in $Python, $powershell, $chrome) {
        if (-not (Test-Path -LiteralPath $program)) { throw "Not found: $program" }
        New-NetFirewallRule -DisplayName "Antitype test: $program" -Direction Outbound -Program $program -Action Block | Out-Null
    }

    # Prove that the guard works before relying on its silence.
    $before = (Get-Date).AddSeconds(-1)
    & $Python -c "import socket, sys`ntry: socket.create_connection(('1.1.1.1', 443), 5)`nexcept OSError: sys.exit(0)`nsys.exit(1)"
    if ($LASTEXITCODE -ne 0) { throw 'The firewall did not block Python.' }
    & $powershell -NoProfile -Command "try { [Net.Sockets.TcpClient]::new('1.1.1.1', 443); exit 1 } catch { exit 0 }"
    if ($LASTEXITCODE -ne 0) { throw 'The firewall did not block PowerShell.' }
    Start-Sleep -Seconds 3
    $seen = @(Get-OutsideConnections $before)
    foreach ($program in 'python.exe', 'powershell.exe') {
        if (-not ($seen -like "$program -> 1.1.1.1:443")) { throw "The guard missed a connection by $program. It saw: $seen" }
    }
    Write-Host "Guard works: it blocked and saw $($seen -join ', ')"
    Start-Sleep -Seconds 1
    (Get-Date).ToString('o') | Set-Content -LiteralPath $since
}
if ($Check) {
    Start-Sleep -Seconds 3
    $after = [datetime]::Parse((Get-Content -LiteralPath $since), $null, 'RoundtripKind')
    $first = Get-WinEvent -LogName Security -Oldest -MaxEvents 1
    if ($first.TimeCreated -gt $after) { throw 'The security log no longer covers the whole run.' }
    $seen = @(Get-OutsideConnections $after)
    if ($seen) { throw "The app tried to contact something beyond this computer:`n$(($seen | Sort-Object -Unique) -join "`n")" }
    Write-Host 'The app contacted nothing beyond this computer.'
}
