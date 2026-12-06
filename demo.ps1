param(
    [string]$BaseUrl = 'http://127.0.0.1:8000'
)

$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    $python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
    & $python -m payment_api.demo --base-url $BaseUrl
    if ($LASTEXITCODE -ne 0) {
        throw "Concurrent refund demo failed with exit code $LASTEXITCODE."
    }
} finally {
    Pop-Location
}
