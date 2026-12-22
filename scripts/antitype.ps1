# Started by Antitype.cmd. Finds or installs Python 3.12, creates the private Python
# environment, then hands over to antitype_local/launcher. No admin rights needed.
# Keep this file ASCII and compatible with Windows PowerShell 5.1.
# Arguments go straight through, for example: Antitype.cmd setup --with kokoro
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
$env:PYTHONUTF8 = '1'
$passed = @($args)
$interactive = $passed -notcontains '--yes'

function Test-Python312 {
    param([string]$Exe, [string[]]$Prefix = @())
    # PowerShell 5.1 turns redirected error output into an exception under 'Stop'.
    $ErrorActionPreference = 'Continue'
    try {
        $found = & $Exe @Prefix -c "import sys,struct; print(sys.executable if sys.version_info[:2] == (3,12) and struct.calcsize('P') == 8 else '')" 2>$null
        if ($LASTEXITCODE -eq 0 -and $found) { return [string]($found | Select-Object -Last 1) }
    } catch { }
    return ''
}

function Find-Python312 {
    $path = ''
    if (Get-Command py -ErrorAction SilentlyContinue) { $path = Test-Python312 -Exe 'py' -Prefix @('-3.12') }
    if (-not $path -and (Get-Command python -ErrorAction SilentlyContinue)) { $path = Test-Python312 -Exe 'python' }
    foreach ($folder in @("$env:LOCALAPPDATA\Programs\Python\Python312", "$env:ProgramFiles\Python312")) {
        if (-not $path -and (Test-Path -LiteralPath "$folder\python.exe")) { $path = Test-Python312 -Exe "$folder\python.exe" }
    }
    return $path
}

$code = 1
try {
    $venvPython = Join-Path $root '.venv-local\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $venvPython) -or -not (Test-Python312 -Exe $venvPython)) {
        $python = Find-Python312
        if (-not $python) {
            Write-Host 'Antitype needs Python 3.12, which is not on this PC.'
            if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
                Start-Process 'https://www.python.org/downloads/windows/'
                throw 'Install 64-bit Python 3.12 from the page that just opened, then double-click Antitype again.'
            }
            if ($interactive) { $null = Read-Host 'Press Enter to install it (about 30 MB), or close this window to cancel' }
            # winget checks the installer against its published SHA-256 before running it.
            & winget install --id Python.Python.3.12 --version 3.12.10 --exact --source winget --scope user --silent --accept-package-agreements --accept-source-agreements
            $python = Find-Python312
            if (-not $python) { throw 'Python 3.12 did not install. Check your internet connection, then double-click Antitype again.' }
        }
        Write-Host 'Creating the private Python environment...'
        & $python -m venv '.venv-local'
        if ($LASTEXITCODE -ne 0) { throw 'The Python environment could not be created. Is the disk full, or the folder read-only?' }
    }
    & $venvPython -m antitype_local.launcher @passed
    $code = $LASTEXITCODE
} catch {
    Write-Host ''
    Write-Host $_.Exception.Message -ForegroundColor Red
}
if ($interactive) {
    if ($code -ne 0) { $null = Read-Host 'Press Enter to close this window' }
    elseif ($passed.Count -gt 0) { Start-Sleep -Seconds 5 }  # Time to read the result.
}
exit $code
