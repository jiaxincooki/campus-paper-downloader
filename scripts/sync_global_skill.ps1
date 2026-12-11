<#
.SYNOPSIS
    Safely mirror the campus-paper-downloader repo into Antigravity's global skills folder
    as a REAL directory (not a Windows Junction, which Antigravity's directory scanner skips).
.DESCRIPTION
    Excludes .git, .venv, .pytest_cache, __pycache__, and temporary files so the global
    skill directory stays lean, self-contained, and automatically discovered in new sessions.
#>
param(
    [string]$Source = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path,
    [string]$Target = (Join-Path $env:USERPROFILE ".gemini\config\skills\campus-paper-downloader")
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path (Join-Path $Source "SKILL.md"))) {
    throw "Source '$Source' does not contain SKILL.md"
}

# Safety guard: if Target is currently a Junction / Symlink, remove ONLY the link itself
# via [System.IO.Directory]::Delete (NEVER Remove-Item -Recurse on a Junction!).
if (Test-Path $Target) {
    $item = Get-Item -LiteralPath $Target -Force
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        Write-Host "[sync] Removing existing reparse point (Junction/Symlink) without touching target: $Target"
        [System.IO.Directory]::Delete($Target)
    }
}

New-Item -ItemType Directory -Path $Target -Force | Out-Null

# Use robocopy /MIR to mirror cleanly while excluding VCS/venv/cache directories
$xd = @(".git", ".venv", ".pytest_cache", "__pycache__", ".cache")
$xf = @("*.pyc", "*.pyo", ".DS_Store")

& robocopy $Source $Target /MIR /NFL /NDL /NJH /NJS /NC /NS /XD $xd /XF $xf | Out-Null
$rc = $LASTEXITCODE
# Robocopy exit codes 0-7 indicate success (bits 0..2 = copied/extra/mismatch); >= 8 is error
if ($rc -ge 8) {
    throw "robocopy failed with exit code $rc"
}

$check = Get-Item -LiteralPath $Target -Force
if ($check.Attributes -band [IO.FileAttributes]::ReparsePoint) {
    throw "Expected a real directory at $Target, but it is still a reparse point!"
}
if (-not (Test-Path (Join-Path $Target "SKILL.md"))) {
    throw "SKILL.md missing after sync at $Target"
}

Write-Host "[sync] OK! Mirrored '$Source' -> '$Target' (real directory, robocopy rc=$rc)"
