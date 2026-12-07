param(
    [switch]$SkipE2E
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
    & $Python -m mypy backend
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host "==> [5/7] Pytest backend suite"
    & $Python -m pytest -q
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host "==> [6/7] Frontend check (typecheck, vitest, build)"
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
