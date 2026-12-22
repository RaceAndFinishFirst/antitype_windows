# Local mode setup; no cloud accounts, admin rights, or API keys required.
param([switch]$WithQwen,[switch]$WithKokoro,[switch]$WithSherpa,[switch]$OptionalOnly,[switch]$SkipPrefetch,[switch]$SkipOllamaPull,[switch]$TextOnly)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$env:PYTHONUTF8 = '1'
if ($TextOnly -and ($WithQwen -or $WithKokoro -or $WithSherpa)) { throw '-TextOnly cannot be combined with speech provider setup.' }
if ($OptionalOnly -and ($TextOnly -or $WithQwen -or (-not ($WithKokoro -or $WithSherpa)))) { throw '-OptionalOnly requires -WithKokoro and/or -WithSherpa; it does not reinstall the base runtime or Qwen.' }
function Invoke-Checked {
    param([string]$Exe, [string[]]$Arguments)
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Command failed: $Exe (exit $LASTEXITCODE)." }
}
# Windows PowerShell 5.1 strips embedded double quotes in native executable arguments.
$pythonCheck = "import sys,struct; assert sys.version_info[:2] == (3,12) and struct.calcsize('P') == 8, '64-bit Python 3.12 required'"
if (-not (Test-Path -LiteralPath '.venv-local\Scripts\python.exe')) {
    if ($OptionalOnly) { throw 'Run the base setup first before adding optional speech providers.' }
    Invoke-Checked -Exe 'python' -Arguments @('-c',$pythonCheck)
    Invoke-Checked -Exe 'python' -Arguments @('-m','venv','.venv-local')
}
$py = Join-Path $PSScriptRoot '.venv-local\Scripts\python.exe'
Invoke-Checked -Exe $py -Arguments @('-c',$pythonCheck)
# The .lock.txt files list exact versions and hashes; pip refuses anything that differs.
if ($WithQwen) {
    Invoke-Checked -Exe $py -Arguments @('-m','pip','install','torch==2.8.0','torchaudio==2.8.0','--index-url','https://download.pytorch.org/whl/cu128')
    # The older qwen-tts package shares its folder with the current one, so it has to go first.
    Invoke-Checked -Exe $py -Arguments @('-m','pip','uninstall','-y','qwen-tts')
    Invoke-Checked -Exe $py -Arguments @('-m','pip','install','--require-hashes','-r','requirements-local-qwen.lock.txt')
    Invoke-Checked -Exe $py -Arguments @('-m','antitype_local','gpu-check')
} elseif (-not ($TextOnly -or $OptionalOnly)) {
    Invoke-Checked -Exe $py -Arguments @('-m','pip','install','--require-hashes','-r','requirements-local.lock.txt')
}
if ($WithKokoro -or $WithSherpa) {
    # Kokoro and Sherpa use the same packages.
    Invoke-Checked -Exe $py -Arguments @('-m','pip','install','--require-hashes','-r','requirements-local-optional.lock.txt')
}
Invoke-Checked -Exe $py -Arguments @('-m','pip','check')
if (-not ($SkipPrefetch -or $TextOnly -or $OptionalOnly)) {
    $prefetchArgs = @('-m','antitype_local','prefetch')
    if ($WithQwen) { $prefetchArgs += '--qwen' }
    Invoke-Checked -Exe $py -Arguments $prefetchArgs
}
if (-not $SkipPrefetch -and ($WithKokoro -or $WithSherpa)) {
    $optionalPrefetch = @('-m','antitype_local','prefetch-optional')
    $optionalCheck = @('-m','antitype_local','check-models')
    if ($WithKokoro) { $optionalPrefetch += '--kokoro'; $optionalCheck += '--kokoro' }
    if ($WithSherpa) { $optionalPrefetch += '--sherpa'; $optionalCheck += '--sherpa' }
    Invoke-Checked -Exe $py -Arguments $optionalPrefetch
    Invoke-Checked -Exe $py -Arguments $optionalCheck
}
if (-not ($SkipOllamaPull -or $OptionalOnly)) {
    if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
        Write-Warning 'Install Ollama from https://ollama.com/download/windows and restart PowerShell, then run ollama pull qwen3:4b-instruct.'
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
Write-Host 'For Qwen cloning, save voice_ref.wav and voice_ref.txt in %LOCALAPPDATA%\Antitype; launch start-local.ps1 -Voice qwen.'
if ($WithKokoro) { Write-Host 'Kokoro voice: run .venv-local\Scripts\python.exe -m antitype_local test-voice --provider kokoro, then launch start-local.ps1 -Voice kokoro -Preload.' }
if ($WithSherpa) { Write-Host 'Sherpa streaming previews: launch start-local.ps1 -Preview sherpa; final transcripts still use English Whisper.' }
