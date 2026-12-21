# Local mode setup; no cloud accounts, admin rights, or API keys required.
param([switch]$WithQwen,[switch]$SkipPrefetch,[switch]$SkipOllamaPull,[switch]$TextOnly)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$env:PYTHONUTF8 = '1'
if ($TextOnly -and $WithQwen) { throw '-TextOnly and -WithQwen cannot be combined.' }
function Invoke-Checked {
    param([string]$Exe, [string[]]$Arguments)
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Command failed: $Exe (exit $LASTEXITCODE)." }
}
# Windows PowerShell 5.1 strips embedded double quotes in native executable arguments.
Invoke-Checked -Exe 'python' -Arguments @('-c',"import sys,struct; assert sys.version_info[:2] == (3,12) and struct.calcsize('P') == 8, '64-bit Python 3.12 required'")
if (-not (Test-Path -LiteralPath '.venv-local\Scripts\python.exe')) {
    Invoke-Checked -Exe 'python' -Arguments @('-m','venv','.venv-local')
}
$py = Join-Path $PSScriptRoot '.venv-local\Scripts\python.exe'
if (-not $TextOnly) { Invoke-Checked -Exe $py -Arguments @('-m','pip','install','--upgrade','pip') }
if ($WithQwen) {
    Invoke-Checked -Exe $py -Arguments @('-m','pip','install','torch==2.8.0','torchaudio==2.8.0','--index-url','https://download.pytorch.org/whl/cu128')
    Invoke-Checked -Exe $py -Arguments @('-m','pip','install','-r','requirements-local-qwen.txt')
    Invoke-Checked -Exe $py -Arguments @('-m','antitype_local','gpu-check')
} elseif (-not $TextOnly) {
    Invoke-Checked -Exe $py -Arguments @('-m','pip','install','-r','requirements-local.txt')
}
Invoke-Checked -Exe $py -Arguments @('-m','pip','check')
if (-not $SkipPrefetch -and -not $TextOnly) {
    $prefetchArgs = @('-m','antitype_local','prefetch')
    if ($WithQwen) { $prefetchArgs += '--qwen' }
    Invoke-Checked -Exe $py -Arguments $prefetchArgs
}
if (-not $SkipOllamaPull) {
    if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
        Write-Warning 'Install Ollama from https://ollama.com/download/windows and restart PowerShell, then run ollama pull qwen3:4b.'
    } else {
        . (Join-Path $PSScriptRoot 'ollama-local.ps1')
        $endpoint = & $py -c "from pathlib import Path; from antitype_local.config import load_config; print(load_config(Path('antitype-local.toml')).endpoint)"
        if ($LASTEXITCODE -ne 0) { throw 'Invalid Antitype configuration.' }
        $model = & $py -c "from pathlib import Path; from antitype_local.config import load_config; print(load_config(Path('antitype-local.toml')).model)"
        if ($LASTEXITCODE -ne 0) { throw 'Invalid Antitype configuration.' }
        $worker = Start-LocalOllama -Endpoint $endpoint.TrimEnd('/')
        try { Invoke-Checked -Exe 'ollama' -Arguments @('pull',$model) } finally { Stop-LocalOllama -Process $worker }
    }
}
if ($TextOnly) {
    Write-Host 'Text-only setup complete. No Whisper or Qwen TTS dependencies were installed.'
    Write-Host 'Start Antitype with: powershell -NoProfile -ExecutionPolicy Bypass -File .\start-local.ps1 -Voice off'
} else {
    Write-Host 'Start Antitype with: powershell -NoProfile -ExecutionPolicy Bypass -File .\start-local.ps1'
}
Write-Host 'For Qwen cloning, add data\voice_ref.wav and voice_ref.txt; launch start-local.ps1 -Voice qwen.'
