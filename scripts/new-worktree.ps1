param(
    [Parameter(Mandatory = $true)]
    [string]$Name,
    [string]$BaseBranch = ""
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Push-Location $RepoRoot

try {
    if ($Name -notmatch '^[a-zA-Z0-9._-]+$') {
        Write-Error "Worktree name '$Name' must contain only [a-zA-Z0-9._-]."
        exit 1
    }

    if (-not $BaseBranch) {
        $BaseBranch = (git rev-parse --abbrev-ref HEAD).Trim()
        if ($LASTEXITCODE -ne 0 -or -not $BaseBranch) {
            Write-Error "Unable to determine current git branch."
            exit 1
        }
    }

    $WorktreeRoot = Join-Path $RepoRoot ".worktrees"
    if (-not (Test-Path $WorktreeRoot)) {
        New-Item -ItemType Directory -Path $WorktreeRoot | Out-Null
    }

    $TargetPath = Join-Path $WorktreeRoot $Name
    if (Test-Path $TargetPath) {
        Write-Error "Target worktree path already exists: $TargetPath"
        exit 1
    }

    git show-ref --verify --quiet "refs/heads/$Name"
    if ($LASTEXITCODE -eq 0) {
        git worktree add $TargetPath $Name
    } else {
        git worktree add -b $Name $TargetPath $BaseBranch
    }
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    $MainVenv = Join-Path $RepoRoot ".venv"
    $WorktreeVenv = Join-Path $TargetPath ".venv"
    if ((Test-Path $MainVenv) -and -not (Test-Path $WorktreeVenv)) {
        cmd /c "mklink /J ""$WorktreeVenv"" ""$MainVenv""" | Out-Null
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }

    $MainNodeModules = Join-Path $RepoRoot "frontend\node_modules"
    $WorktreeNodeModules = Join-Path $TargetPath "frontend\node_modules"
    if ((Test-Path $MainNodeModules) -and -not (Test-Path $WorktreeNodeModules)) {
        cmd /c "mklink /J ""$WorktreeNodeModules"" ""$MainNodeModules""" | Out-Null
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }

    Write-Host "Worktree ready: $TargetPath (branch '$Name' from '$BaseBranch')"
    Write-Host "Cleanup note: NEVER run Remove-Item -Recurse over NTFS junctions; remove junctions with 'cmd /c rmdir' before 'git worktree remove'."
} finally {
    Pop-Location
}
