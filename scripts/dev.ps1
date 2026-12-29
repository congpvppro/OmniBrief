param(
    [int]$Port = 8000,
    [string]$BindHost = "127.0.0.1",
    [switch]$Migrate,
    [switch]$WithFrontend
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Push-Location $RepoRoot

$FrontendProc = $null

try {
    $Python = Join-Path $RepoRoot ".venv\Scripts\python.exe"
    $Alembic = Join-Path $RepoRoot ".venv\Scripts\alembic.exe"
    if (-not (Test-Path $Python)) {
        Write-Error "Virtual environment not found at $Python"
        exit 1
    }

    # 1. Clear stale Python/uvicorn listeners on the target port (Windows SO_REUSEADDR guard).
    $Listeners = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    if ($Listeners) {
        $OwningPids = $Listeners | Select-Object -ExpandProperty OwningProcess -Unique | Where-Object { $_ -gt 0 }
        foreach ($ProcId in $OwningPids) {
            $Proc = Get-CimInstance Win32_Process -Filter "ProcessId=$ProcId" -ErrorAction SilentlyContinue
            $ProcName = if ($Proc) { "$($Proc.Name)" } else { "unknown" }
            $CmdLine = if ($Proc) { "$($Proc.CommandLine)" } else { "" }
            if ($ProcName -match 'python' -or $CmdLine -match 'uvicorn') {
                Write-Host "Clearing stale backend listener PID $ProcId ($ProcName) on port $Port..." -ForegroundColor Yellow
                & cmd /c "taskkill /F /T /PID $ProcId" | Out-Null
            } else {
                Write-Error "Port ${Port} is already in use by non-backend process PID $ProcId ($ProcName)."
                exit 1
            }
        }
        Start-Sleep -Milliseconds 300
    }

    # 2. Check Alembic revision drift against head.
    if (Test-Path $Alembic) {
        $prevPref = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        $CurrentOut = (& $Alembic -c backend\alembic.ini current 2>&1 | Out-String).Trim()
        $CurrentCode = $LASTEXITCODE
        $HeadsOut = (& $Alembic -c backend\alembic.ini heads 2>&1 | Out-String).Trim()
        $ErrorActionPreference = $prevPref

        if ($CurrentCode -eq 0 -and $CurrentOut -notmatch '\(head\)') {
            if ($Migrate) {
                Write-Host "Database schema behind head; running 'alembic upgrade head'..." -ForegroundColor Yellow
                & $Alembic -c backend\alembic.ini upgrade head
                if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
            } else {
                Write-Host "[WARN] Alembic schema drift detected. Current: '$CurrentOut' | Head: '$HeadsOut'" -ForegroundColor Yellow
                Write-Host "       Run: .\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head (or pass -Migrate)." -ForegroundColor Yellow
            }
        } elseif ($CurrentCode -ne 0) {
            Write-Host "[WARN] Could not check Alembic revision ($CurrentOut)." -ForegroundColor Yellow
        }
    }

    # 3. Optionally start Vite frontend dev server on port 5173 if not already running.
    if ($WithFrontend) {
        $FeListener = Get-NetTCPConnection -LocalPort 5173 -State Listen -ErrorAction SilentlyContinue
        if ($FeListener) {
            Write-Host "Frontend dev server already listening on port 5173."
        } else {
            Write-Host "Starting Vite frontend dev server on http://localhost:5173..."
            $FrontendProc = Start-Process -FilePath "npm.cmd" -ArgumentList "--prefix", "frontend", "run", "dev" -WorkingDirectory $RepoRoot -PassThru -NoNewWindow
            Write-Host "Frontend PID: $($FrontendProc.Id)"
        }
    }

    $LogDir = Join-Path $RepoRoot ".scratch\logs"
    if (-not (Test-Path $LogDir)) {
        New-Item -ItemType Directory -Path $LogDir | Out-Null
    }
    $LogFile = Join-Path $LogDir "backend-dev.log"
    [System.IO.File]::WriteAllText($LogFile, "", (New-Object System.Text.UTF8Encoding($false)))

    Write-Host "Web UI: http://localhost:5173 | API: http://${BindHost}:${Port} | Ready: http://${BindHost}:${Port}/api/v1/health/ready | Log: .scratch/logs/backend-dev.log" -ForegroundColor Cyan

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
    if ($FrontendProc -and (-not $FrontendProc.HasExited)) {
        & cmd /c "taskkill /F /T /PID $($FrontendProc.Id)" | Out-Null
    }
    Pop-Location
}
