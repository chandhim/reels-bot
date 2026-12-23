# Build a zip of reels-bot to copy to another Windows PC.
#
#     powershell -ExecutionPolicy Bypass -File scripts\make_package.ps1
#
# The zip holds only committed files (git archive), so .env, data\ (tokens, database, logs), work\ (videos),
# .venv and node_modules never go in it. On the other PC: unzip, double-click "Start reels-bot".

[CmdletBinding()]
param([switch]$AllowUncommitted)

$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $Root

if (-not (Get-Command git -ErrorAction SilentlyContinue)) { throw "git is needed to build the package." }
$dirty = git status --porcelain
if ($dirty -and -not $AllowUncommitted) {
    throw "There are uncommitted changes, which would not be in the zip. Commit them first (or pass -AllowUncommitted)."
}

$version = (Select-String -Path "pyproject.toml" -Pattern '^version\s*=\s*"([^"]+)"').Matches[0].Groups[1].Value
$commit = (git rev-parse --short HEAD).Trim()
New-Item -ItemType Directory -Force "dist" | Out-Null
$zip = Join-Path $Root "dist\reels-bot-$version-$commit.zip"
git archive --format=zip --prefix="reels-bot/" -o $zip HEAD
if ($LASTEXITCODE -ne 0) { throw "git archive failed." }

$sizeMb = [math]::Round((Get-Item $zip).Length / 1MB, 1)
Write-Host "Built $zip ($sizeMb MB)."
Write-Host "On the other PC: unzip it, open the reels-bot folder and double-click 'Start reels-bot'."
