<#
.SYNOPSIS
    One-click Windows setup for reels-bot Studio:
    creates .venv, installs Python & Node dependencies, builds native .exe launchers,
    and creates Desktop & Start Menu shortcuts.
#>
[CmdletBinding()]
param(
    [switch]$SkipShortcuts
)

$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $Root

Write-Host "==> Setting up reels-bot Studio in $Root" -ForegroundColor Cyan

# 1. Create Python 3.12/3.11 virtual environment if missing
$VenvPy = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $VenvPy)) {
    Write-Host "==> Creating virtual environment (.venv)..." -ForegroundColor Cyan
    if (Get-Command py -ErrorAction SilentlyContinue) {
        & py -3.12 -m venv .venv
        if ($LASTEXITCODE -ne 0) { & py -3.11 -m venv .venv }
    } else {
        & python -m venv .venv
    }
    if (-not (Test-Path $VenvPy)) {
        throw "Failed to create .venv. Please install Python 3.12: winget install Python.Python.3.12"
    }
}

# 2. Install package + extras
Write-Host "==> Installing Python packages..." -ForegroundColor Cyan
& $VenvPy -m pip install --upgrade pip
& $VenvPy -m pip install -e ".[all]"
if ($LASTEXITCODE -ne 0) { throw "pip install failed." }

# 3. Install Playwright Chromium
Write-Host "==> Ensuring Playwright Chromium..." -ForegroundColor Cyan
& $VenvPy -m playwright install chromium

# 4. Install Remotion Node packages
$RemotionDir = Join-Path $Root "remotion"
if ((Test-Path (Join-Path $RemotionDir "package.json")) -and -not (Test-Path (Join-Path $RemotionDir "node_modules\remotion"))) {
    Write-Host "==> Installing Remotion packages..." -ForegroundColor Cyan
    Push-Location $RemotionDir
    try {
        & npm install
        if ($LASTEXITCODE -ne 0) { throw "npm install failed in remotion/." }
    } finally {
        Pop-Location
    }
}

# 5. Build native Windows executables & shortcuts
Write-Host "==> Building native Windows executables..." -ForegroundColor Cyan
$BuildScript = Join-Path $PSScriptRoot "build_exe.ps1"
if ($SkipShortcuts) {
    & $BuildScript
} else {
    & $BuildScript -CreateShortcuts
}

Write-Host ""
Write-Host "Setup complete!" -ForegroundColor Green
Write-Host "  Desktop App : $Root\dist\reels-bot Studio.exe"
Write-Host "  CLI Tool    : $Root\dist\reels-bot.exe"
Write-Host "  Next step   : Run 'dist\reels-bot.exe doctor' to check API keys & system tools."
