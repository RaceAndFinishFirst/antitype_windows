# Optional lifelike face for the local runtime. Needs an NVIDIA GPU; installs nothing into .venv-local.
# -NoTensorRT skips NVIDIA's proprietary TensorRT package and uses the slower PyTorch renderer.
param([switch]$NoTensorRT,[switch]$SkipCheck)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$env:PYTHONUTF8 = '1'
function Invoke-Checked {
    param([string]$Exe, [string[]]$Arguments)
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Command failed: $Exe (exit $LASTEXITCODE)." }
}
$local = Join-Path $PSScriptRoot '.venv-local\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $local)) { throw 'Run setup-local-windows.ps1 first.' }
$py = Join-Path $PSScriptRoot '.venv-face\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $py)) { Invoke-Checked -Exe $local -Arguments @('-m','venv','.venv-face') }
Invoke-Checked -Exe $py -Arguments @('-m','pip','install','--upgrade','pip')
Invoke-Checked -Exe $py -Arguments @('-m','pip','install','--no-deps','--require-hashes','-r','requirements-local-face-torch.lock.txt')
Invoke-Checked -Exe $py -Arguments @('-m','pip','install','--require-hashes','-r','requirements-local-face.lock.txt')
if (-not $NoTensorRT) {
    Write-Host 'Installing NVIDIA TensorRT, which is proprietary software under NVIDIA''s own license. Use -NoTensorRT to skip it.'
    & $py -m pip install --require-hashes -r requirements-local-face-tensorrt.lock.txt
    if ($LASTEXITCODE -ne 0) { Write-Warning 'TensorRT did not install. The face will use the slower PyTorch renderer.' }
}
Invoke-Checked -Exe $py -Arguments @('-P','antitype_local\face_worker.py','--download','data\local-models\talkinghead')
if (-not $SkipCheck) {
    Write-Host 'Rendering a sample. The first run can take several minutes while it prepares the GPU.'
    Invoke-Checked -Exe $local -Arguments @('-m','antitype_local','face-check')
}
$personal = Join-Path $env:LOCALAPPDATA 'Antitype'
New-Item -ItemType Directory -Force -Path $personal | Out-Null
Write-Host "To use your own face, save a sharp, front-facing, closed-mouth photo as $personal\face.jpg. That folder does not sync to OneDrive."
Write-Host 'Start Antitype with: powershell -NoProfile -ExecutionPolicy Bypass -File .\start-local.ps1 -Face'
