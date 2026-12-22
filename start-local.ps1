param([ValidateSet('system','qwen','flite','kokoro','off')][string]$Voice='system',[switch]$Smoke,[string]$Model,[switch]$NoBrowser,[switch]$IgnoreWebSettings,[switch]$SyntheticAudio,[ValidateSet('whisper','sherpa')][string]$Preview,[switch]$Preload,[switch]$Face,[Alias("Connect")][switch]$Phone,[Alias("PairConnect")][switch]$PairPhone)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
if ($Smoke -and $NoBrowser) { throw '-NoBrowser is only used for normal server launch.' }
if ($SyntheticAudio -and -not $Smoke) { throw '-SyntheticAudio requires -Smoke.' }
if ($Smoke -and ($IgnoreWebSettings -or $Preview -or $Preload -or $Face -or $Phone -or $PairPhone)) { throw '-Preview, -Preload, -Face, -Phone and -PairPhone require a normal dashboard launch.' }
$python = Join-Path $PSScriptRoot '.venv-local\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { throw 'Run setup-local-windows.ps1 first.' }
. (Join-Path $PSScriptRoot 'ollama-local.ps1')
$endpoint = & $python -c "from pathlib import Path; from antitype_local.config import load_config; print(load_config(Path('antitype-local.toml')).endpoint)"
if ($LASTEXITCODE -ne 0) { throw 'Invalid Antitype configuration.' }
$worker = Start-LocalOllama -Endpoint $endpoint.TrimEnd('/')
try {
    $arguments = @('-m', 'antitype_local', $(if ($Smoke) { 'smoke' } else { 'serve' }))
    if ($PSBoundParameters.ContainsKey('Voice')) { $arguments += @('--voice', $Voice) }
    if ($Model) { $arguments += @('--model', $Model) }
    if ($NoBrowser) { $arguments += '--no-browser' }
    if ($IgnoreWebSettings) { $arguments += '--ignore-web-settings' }
    if ($SyntheticAudio) { $arguments += '--synthetic-audio' }
    if ($Preview) { $arguments += @('--preview', $Preview) }
    if ($Preload) { $arguments += '--preload-brain' }
    if ($Face) { $arguments += '--face' }
    if ($Phone) { $arguments += '--connect' }
    if ($PairPhone) { $arguments += '--pair-connect' }
    & $python @arguments
    $result = $LASTEXITCODE
} finally { Stop-LocalOllama -Process $worker }
exit $result
