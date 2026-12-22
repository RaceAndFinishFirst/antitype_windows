# Experimental computer control with a local model. Read HANDS_WINDOWS.md first.
param([string]$Task,[switch]$Check,[switch]$DryRun,[switch]$Auto)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$python = Join-Path $PSScriptRoot '.venv-local\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { throw 'Run setup-local-windows.ps1 first.' }
if ($Check) { & $python -m antitype_local hands --check; exit $LASTEXITCODE }
if (-not $Task) { throw 'Describe the task with -Task, or use -Check.' }
$config = & $python -c "from pathlib import Path; from antitype_local.config import load_config; c = load_config(Path('antitype-local.toml')); print(c.endpoint); print(c.hands_enabled)"
if ($LASTEXITCODE -ne 0) { throw 'Invalid Antitype configuration.' }
if ($config[1] -ne 'True') { throw 'Computer control is off. Read HANDS_WINDOWS.md, then set enabled = true under [hands] in antitype-local.toml.' }
. (Join-Path $PSScriptRoot 'ollama-local.ps1')
$worker = Start-LocalOllama -Endpoint $config[0].TrimEnd('/')
try {
    $arguments = @('-m', 'antitype_local', 'hands', '--task', $Task)
    if ($DryRun) { $arguments += '--dry-run' }
    if ($Auto) { $arguments += '--auto' }
    & $python @arguments
    $result = $LASTEXITCODE
} finally { Stop-LocalOllama -Process $worker }
exit $result
