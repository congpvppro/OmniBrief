$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$HookPath = Join-Path $RepoRoot ".git\hooks\pre-commit"

$HookContent = @'
#!/bin/sh
set -e

if [ -x ".venv/Scripts/python.exe" ]; then
  PYTHON=".venv/Scripts/python.exe"
elif [ -x ".venv/bin/python" ]; then
  PYTHON=".venv/bin/python"
else
  echo "pre-commit: .venv python not found; skipping local Python checks." >&2
  exit 0
fi

STAGED_ENV_EXAMPLE="$(git diff --cached --name-only -- .env.example)"
if [ -n "$STAGED_ENV_EXAMPLE" ]; then
  "$PYTHON" scripts/check_secrets_example.py
fi

STAGED_PY="$(git diff --cached --name-only --diff-filter=ACMR -z -- '*.py' | tr '\0' ' ')"
if [ -n "$STAGED_PY" ]; then
  git diff --cached --name-only --diff-filter=ACMR -z -- '*.py' | xargs -0 -r "$PYTHON" -m ruff check
  git diff --cached --name-only --diff-filter=ACMR -z -- '*.py' | xargs -0 -r "$PYTHON" -m ruff format --check
fi
'@

$LfContent = $HookContent -replace "`r`n", "`n"
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText($HookPath, $LfContent, $Utf8NoBom)
Write-Host "Installed pre-commit hook at $HookPath"
