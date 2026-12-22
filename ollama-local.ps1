# Starts a dedicated, loopback-only Ollama instance with cloud disabled.
function Start-LocalOllama {
    param([string]$Endpoint = 'http://127.0.0.1:11435')
    $uri = [Uri]$Endpoint
    if ($uri.Scheme -ne 'http' -or $uri.Host -ne '127.0.0.1' -or $uri.Port -le 0) { throw 'Ollama endpoint must be loopback.' }
    $exe = (Get-Command ollama -ErrorAction Stop).Source
    $probe = New-Object System.Net.Sockets.TcpClient
    try { $probe.Connect('127.0.0.1', $uri.Port); $occupied = $true } catch { $occupied = $false } finally { $probe.Dispose() }
    if ($occupied) { throw "Port $($uri.Port) is already in use. Stop the existing dedicated Ollama instance before retrying. No existing process was stopped." }
    $env:OLLAMA_HOST = "127.0.0.1:$($uri.Port)"
    $env:OLLAMA_NO_CLOUD = '1'
    # Ignore any extra websites this PC allows to use Ollama.
    $env:OLLAMA_ORIGINS = ''
    $env:OLLAMA_NUM_PARALLEL = '1'
    $env:OLLAMA_MAX_LOADED_MODELS = '1'
    # Preserve downloaded blobs in the shared Ollama model store.
    $env:OLLAMA_NOPRUNE = '1'
    $process = Start-Process -FilePath $exe -ArgumentList 'serve' -WindowStyle Hidden -PassThru
    try {
        # A cold start has taken about a minute on a busy PC.
        $waited = [Diagnostics.Stopwatch]::StartNew()
        while ($waited.Elapsed.TotalSeconds -lt 120) {
            if ($process.HasExited) { throw 'The local Ollama server exited during startup.' }
            try { $null = Invoke-RestMethod -Uri "$Endpoint/api/tags" -TimeoutSec 1 -ErrorAction Stop; return $process } catch { Start-Sleep -Milliseconds 500 }
        }
        throw 'Ollama did not become ready. Verify the Ollama installation.'
    } catch { if (-not $process.HasExited) { Stop-Process -InputObject $process -ErrorAction SilentlyContinue }; throw }
}
function Stop-LocalOllama {
    param($Process)
    if ($null -ne $Process -and -not $Process.HasExited) { Stop-Process -InputObject $Process -ErrorAction SilentlyContinue }
}
