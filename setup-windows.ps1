# Install into a project-local environment; no administrator rights required.
param([switch]$SkipPrefetch)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$env:PYTHONUTF8 = '1'

function Invoke-Checked {
    param([string]$Exe, [string[]]$Arguments)
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Exe failed (exit $LASTEXITCODE)." }
}

Invoke-Checked -Exe 'python' -Arguments @('-c', 'import sys; assert sys.version_info[:2] == (3, 12), "Python 3.12 is required"')
if (-not (Test-Path -LiteralPath '.venv\Scripts\python.exe')) {
    Invoke-Checked -Exe 'python' -Arguments @('-m', 'venv', '.venv')
}
$py = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
Invoke-Checked -Exe $py -Arguments @('-m', 'pip', 'install', '--upgrade', 'pip')
# Matching CUDA packages from the official PyTorch wheel index.
Invoke-Checked -Exe $py -Arguments @('-m', 'pip', 'install', 'torch==2.8.0', 'torchaudio==2.8.0', '--index-url', 'https://download.pytorch.org/whl/cu128')
Invoke-Checked -Exe $py -Arguments @('-m', 'pip', 'install', '-e', '.')
Invoke-Checked -Exe $py -Arguments @('-m', 'pip', 'check')
Invoke-Checked -Exe $py -Arguments @('-m', 'antitype.cli', 'gpu-check')

if (-not (Test-Path -LiteralPath '.env')) {
    Copy-Item -LiteralPath '.env.example' -Destination '.env'
}
New-Item -ItemType Directory -Path 'data' -Force | Out-Null
if (-not $SkipPrefetch) {
    Invoke-Checked -Exe $py -Arguments @('-m', 'antitype.cli', 'prefetch')
}
if (-not (Get-Command sox -ErrorAction SilentlyContinue)) {
    Write-Warning 'SoX not found. If Qwen needs it, install with winget install --id ChrisBagwell.SoX -e and reopen PowerShell.'
}
Write-Host 'Next: fill .env with your credentials and put your own voice_ref.wav and voice_ref.txt in data.'
Write-Host 'Run: .\.venv\Scripts\python.exe -m antitype.cli test-voice'
