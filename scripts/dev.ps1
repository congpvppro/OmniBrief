param(
    [int]$Port = 8000,
    [string]$BindHost = "127.0.0.1"
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Push-Location $RepoRoot

try {
    $Python = Join-Path $RepoRoot ".venv\Scripts\python.exe"
    if (-not (Test-Path $Python)) {
        Write-Error "Virtual environment not found at $Python"
        exit 1
    }

    $LogDir = Join-Path $RepoRoot ".scratch\logs"
    if (-not (Test-Path $LogDir)) {
        New-Item -ItemType Directory -Path $LogDir | Out-Null
    }
    $LogFile = Join-Path $LogDir "backend-dev.log"
    [System.IO.File]::WriteAllText($LogFile, "", (New-Object System.Text.UTF8Encoding($false)))
    Write-Host "Starting FastAPI backend at http://${BindHost}:${Port} (tee -> $LogFile)"

    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $Python -m uvicorn app.main:create_app --factory --app-dir backend --host $BindHost --port $Port --reload --reload-dir backend 2>&1 |
            ForEach-Object { "$_"; Add-Content -Path $LogFile -Value "$_" }
    } finally {
        $ErrorActionPreference = $prevPref
    }
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
