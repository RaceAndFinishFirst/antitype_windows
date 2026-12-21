param([ValidateSet('system','qwen','off')][string]$Voice='system',[switch]$Smoke,[string]$Model,[switch]$NoBrowser)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
if ($Smoke -and $NoBrowser) { throw '-NoBrowser is only used for normal server launch.' }
$python = Join-Path $PSScriptRoot '.venv-local\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { throw 'Run setup-local-windows.ps1 first.' }
. (Join-Path $PSScriptRoot 'ollama-local.ps1')
$endpoint = & $python -c "from pathlib import Path; from antitype_local.config import load_config; print(load_config(Path('antitype-local.toml')).endpoint)"
if ($LASTEXITCODE -ne 0) { throw 'Invalid Antitype configuration.' }
$worker = Start-LocalOllama -Endpoint $endpoint.TrimEnd('/')
try {
    $arguments = @('-m', 'antitype_local', $(if ($Smoke) { 'smoke' } else { 'serve' }), '--voice', $Voice)
    if ($Model) { $arguments += @('--model', $Model) }
    if ($NoBrowser) { $arguments += '--no-browser' }
    & $python @arguments
    $result = $LASTEXITCODE
} finally { Stop-LocalOllama -Process $worker }
exit $result
