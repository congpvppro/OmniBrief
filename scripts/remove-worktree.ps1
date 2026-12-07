param(
    [Parameter(Mandatory = $true)]
    [string]$Name,
    [switch]$DeleteBranch,
    [switch]$Force
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Push-Location $RepoRoot

function Remove-JunctionSafely {
    param([string]$JunctionPath)
    if (-not (Test-Path -LiteralPath $JunctionPath)) {
        return
    }
    $Item = Get-Item -LiteralPath $JunctionPath -Force
    $IsReparsePoint = ($Item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0
    if (-not $IsReparsePoint) {
        Write-Error "Refusing to remove '$JunctionPath': expected an NTFS junction (ReparsePoint) rather than a real directory."
        exit 1
    }
    & cmd /c "rmdir ""$JunctionPath"""
    if ($LASTEXITCODE -ne 0) {
        Write-Error "Failed to unlink junction '$JunctionPath' (exit code $LASTEXITCODE)."
        exit $LASTEXITCODE
    }
}

try {
    if ($Name -notmatch '^[a-zA-Z0-9._-]+$') {
        Write-Error "Worktree name '$Name' must contain only [a-zA-Z0-9._-]."
        exit 1
    }

    $TargetPath = Join-Path (Join-Path $RepoRoot ".worktrees") $Name
    if (Test-Path -LiteralPath $TargetPath) {
        Remove-JunctionSafely -JunctionPath (Join-Path $TargetPath ".venv")
        Remove-JunctionSafely -JunctionPath (Join-Path $TargetPath "frontend\node_modules")

        if ($Force) {
            git worktree remove --force $TargetPath
        } else {
            git worktree remove $TargetPath
        }
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    } else {
        Write-Host "Worktree directory not present at $TargetPath; pruning metadata."
    }

    git worktree prune
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    if ($DeleteBranch) {
        git show-ref --verify --quiet "refs/heads/$Name"
        if ($LASTEXITCODE -eq 0) {
            if ($Force) {
                git branch -D $Name
            } else {
                git branch -d $Name
            }
            if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        }
    }

    Write-Host "Cleaned up worktree '$Name'."
} finally {
    Pop-Location
}
