param(
    [switch]$Fast,
    [switch]$Fix,
    [switch]$SkipE2E,
    [switch]$OnlyE2E,
    [switch]$RequirePostgres
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Push-Location $RepoRoot

function Get-NormalizedDbUrl {
    param([string]$Url)
    if ([string]::IsNullOrWhiteSpace($Url)) { return "" }
    $trimmed = $Url.Trim().Trim('"').Trim("'")
    if ($trimmed.StartsWith("postgresql+asyncpg://")) {
        $trimmed = "postgresql://" + $trimmed.Substring("postgresql+asyncpg://".Length)
    }
    return $trimmed
}

function Get-AppDatabaseUrl {
    if ($env:APP_DATABASE_URL) {
        return $env:APP_DATABASE_URL
    }
    $EnvPath = Join-Path $RepoRoot ".env"
    if (Test-Path $EnvPath) {
        foreach ($line in (Get-Content -Path $EnvPath -ErrorAction SilentlyContinue)) {
            if ($line -match '^\s*APP_DATABASE_URL\s*=\s*(.+)\s*$') {
                return $Matches[1]
            }
        }
    }
    return ""
}

try {
    $Python = Join-Path $RepoRoot ".venv\Scripts\python.exe"
    if (-not (Test-Path $Python)) {
        Write-Error "Virtual environment not found at $Python"
        exit 1
    }

    if ($OnlyE2E) {
        Write-Host "==> [1/1] Cumulative Playwright E2E regression (-OnlyE2E)"
        npm --prefix frontend run test:e2e
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        Write-Host "E2E CHECKS PASSED."
        exit 0
    }

    if ($Fix) {
        Write-Host "==> [Fix] Ruff check --fix & format"
        & $Python -m ruff check --fix .
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        & $Python -m ruff format .
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }

    if ($Fast) {
        Write-Host "==> [1/5] Secret scan on .env.example"
        & $Python scripts\check_secrets_example.py
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

        Write-Host "==> [2/5] Ruff lint"
        & $Python -m ruff check .
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

        Write-Host "==> [3/5] Ruff format check"
        & $Python -m ruff format --check .
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

        Write-Host "==> [4/5] Mypy strict typecheck"
        & $Python -m mypy backend agent
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

        Write-Host "==> [5/5] Frontend guardrails + TypeScript check"
        npm --prefix frontend run lint
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        npm --prefix frontend run typecheck
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

        Write-Host "FAST CHECKS PASSED."
        exit 0
    }

    Write-Host "==> [1/7] Secret scan on .env.example"
    & $Python scripts\check_secrets_example.py
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host "==> [2/7] Ruff lint"
    & $Python -m ruff check .
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host "==> [3/7] Ruff format check"
    & $Python -m ruff format --check .
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host "==> [4/7] Mypy strict typecheck"
    & $Python -m mypy backend agent
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host "==> [5/7] Pytest backend suite"
    $RawTestDb = $env:TEST_DATABASE_URL
    if ([string]::IsNullOrWhiteSpace($RawTestDb)) {
        if ($RequirePostgres) {
            Write-Error "TEST_DATABASE_URL is not set and -RequirePostgres was passed. Set an isolated local test database URL (not APP_DATABASE_URL)."
            exit 1
        }
        Write-Host "[WARN] TEST_DATABASE_URL is not set; PostgreSQL integration tests will be skipped locally (CI runs them against pgvector/pg16)." -ForegroundColor Yellow
    } else {
        $NormTestDb = Get-NormalizedDbUrl -Url $RawTestDb
        $NormAppDb = Get-NormalizedDbUrl -Url (Get-AppDatabaseUrl)
        if ($NormAppDb -and ($NormTestDb -eq $NormAppDb)) {
            Write-Error "CONF-05 violation: TEST_DATABASE_URL matches APP_DATABASE_URL. Point TEST_DATABASE_URL at an isolated test database."
            exit 1
        }
    }

    & $Python -m pytest -q
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host "==> [6/7] Frontend check (lint, typecheck, vitest, build)"
    npm --prefix frontend run check
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    if (-not $SkipE2E) {
        Write-Host "==> [7/7] Cumulative Playwright E2E regression"
        npm --prefix frontend run test:e2e
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    } else {
        Write-Host "==> [7/7] Skipped Playwright E2E (-SkipE2E)"
    }

    Write-Host "ALL CHECKS PASSED."
} finally {
    Pop-Location
}
