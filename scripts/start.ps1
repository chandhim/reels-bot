# One-click start for reels-bot (run by "Start reels-bot.cmd").
#
# First run on a PC: installs what is missing (Python 3.12, Node LTS, FFmpeg, espeak-ng via winget),
# builds .venv, installs the Python packages, Playwright's Chromium and the Remotion packages, creates .env
# and a desktop shortcut. Every run: opens the dashboard, where the rest of the work happens.
# Each step is skipped when it is already done, so later starts take a few seconds.

[CmdletBinding()]
param(
    [int]$Port = 8765,
    [switch]$NoBrowser,
    [switch]$NoShortcut
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $Root
$Host.UI.RawUI.WindowTitle = "reels-bot (close this window to stop it)"
$Venv = Join-Path $Root ".venv"
$Python = Join-Path $Venv "Scripts\python.exe"
$Bot = Join-Path $Venv "Scripts\reels-bot.exe"
$StampFile = Join-Path $Root "data\setup-stamp.json"
$Url = "http://127.0.0.1:$Port/"

function Step([string]$Text) { Write-Host ""; Write-Host "> $Text" -ForegroundColor Cyan }
function Say([string]$Text) { Write-Host "  $Text" }
function Test-Command([string]$Name) { [bool](Get-Command $Name -ErrorAction SilentlyContinue) }

function Update-PathFromSystem {
    # winget installs change PATH for new windows only; pick the change up here too.
    $machine = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $user = [Environment]::GetEnvironmentVariable("Path", "User")
    $env:Path = "$machine;$user"
}

function Install-WithWinget([string]$Id, [string]$Name) {
    if (-not (Test-Command "winget")) {
        throw "winget is missing, so $Name cannot be installed automatically. Install 'App Installer' from the Microsoft Store, or install $Name yourself, then start reels-bot again."
    }
    Say "Installing $Name. Windows may ask for permission."
    winget install --exact --id $Id --silent --accept-package-agreements --accept-source-agreements | Out-Host
    if ($LASTEXITCODE -ne 0 -and $LASTEXITCODE -ne -1978335189) {  # that code means "already installed"
        throw "Installing $Name failed (winget exit code $LASTEXITCODE)."
    }
    Update-PathFromSystem
}

function Invoke-Checked([string]$What, [scriptblock]$Command) {
    & $Command
    if ($LASTEXITCODE -ne 0) { throw "$What failed (exit code $LASTEXITCODE). The output above says why." }
}

function Read-Stamps {
    $stamps = @{}
    if (Test-Path $StampFile) {
        # Windows PowerShell 5.1 has no ConvertFrom-Json -AsHashtable.
        $saved = Get-Content $StampFile -Raw | ConvertFrom-Json
        foreach ($property in $saved.PSObject.Properties) { $stamps[$property.Name] = $property.Value }
    }
    return $stamps
}

function Save-Stamps($Stamps) {
    New-Item -ItemType Directory -Force (Split-Path $StampFile) | Out-Null
    $Stamps | ConvertTo-Json | Set-Content $StampFile -Encoding UTF8
}

function Get-FileStamp([string]$Path) {
    if (-not (Test-Path $Path)) { return "missing" }
    return (Get-FileHash $Path -Algorithm SHA256).Hash
}

function Test-Dashboard {
    try {
        $client = [System.Net.Sockets.TcpClient]::new()
        $ok = $client.ConnectAsync("127.0.0.1", $Port).Wait(500)
        $client.Dispose()
        return $ok
    } catch { return $false }
}

function Find-Python312 {
    if (Test-Command "py") {
        $exe = & py -3.12 -c "import sys; print(sys.executable)" 2>$null
        if ($LASTEXITCODE -eq 0 -and $exe) { return $exe.Trim() }
    }
    $default = Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"
    if (Test-Path $default) { return $default }
    return $null
}

function Install-Tools {
    Step "Checking the tools reels-bot needs"
    if (-not (Find-Python312)) { Install-WithWinget "Python.Python.3.12" "Python 3.12" }
    $node = if (Test-Command "node") { (& node --version) -replace "[^\d.]", "" } else { "" }
    if (-not $node -or [int]($node.Split(".")[0]) -lt 20) { Install-WithWinget "OpenJS.NodeJS.LTS" "Node.js LTS" }
    if (-not (Test-Command "ffmpeg")) { Install-WithWinget "Gyan.FFmpeg" "FFmpeg" }
    $espeak = Join-Path $env:ProgramFiles "eSpeak NG\espeak-ng.exe"
    if (-not (Test-Command "espeak-ng") -and -not (Test-Path $espeak)) { Install-WithWinget "eSpeak-NG.eSpeak-NG" "espeak-ng" }
    Say "Python, Node, FFmpeg and espeak-ng are installed."
}

function Install-Packages {
    $stamps = Read-Stamps
    if (-not (Test-Path $Python)) {
        Step "Creating the Python environment (.venv)"
        $py312 = Find-Python312
        if (-not $py312) { throw "Python 3.12 is still not found. Open a new window and start reels-bot again." }
        Invoke-Checked "Creating .venv" { & $py312 -m venv $Venv }
        $stamps = @{}
    }
    $pyproject = Get-FileStamp (Join-Path $Root "pyproject.toml")
    if ($stamps["python"] -ne $pyproject -or -not (Test-Path $Bot)) {
        Step "Installing the Python packages (the first time takes 5 to 15 minutes)"
        Invoke-Checked "Updating pip" { & $Python -m pip install --upgrade pip --quiet }
        & $Python -m pip install -e ".[all]"
        if ($LASTEXITCODE -ne 0) {
            throw "Installing the Python packages failed (exit code $LASTEXITCODE). If a reels-bot job is running (a scheduled one, or another reels-bot window), wait for it to finish and try again."
        }
        $stamps["python"] = $pyproject
        Save-Stamps $stamps
    }
    if (-not $stamps["chromium"]) {
        Step "Installing the browser reels-bot records with"
        Invoke-Checked "Installing Chromium" { & $Python -m playwright install chromium }
        $stamps["chromium"] = "done"
        Save-Stamps $stamps
    }
    $remotion = Join-Path $Root "remotion"
    $lock = Get-FileStamp (Join-Path $remotion "package-lock.json")
    if ($stamps["remotion"] -ne $lock -or -not (Test-Path (Join-Path $remotion "node_modules"))) {
        Step "Installing the video renderer (Remotion)"
        Push-Location $remotion
        try {
            if (Test-Path "package-lock.json") { Invoke-Checked "npm ci" { & npm ci --no-audit --no-fund } }
            else { Invoke-Checked "npm install" { & npm install --no-audit --no-fund } }
        } finally { Pop-Location }
        $stamps["remotion"] = $lock
        Save-Stamps $stamps
    }
}

function Initialize-Files {
    $envFile = Join-Path $Root ".env"
    if (-not (Test-Path $envFile)) {
        Copy-Item (Join-Path $Root ".env.example") $envFile
        Say "Created .env. Add your keys on the dashboard's Setup page."
    }
    New-Item -ItemType Directory -Force (Join-Path $Root "data\logs") | Out-Null
}

function New-DesktopShortcut {
    $desktop = [Environment]::GetFolderPath("Desktop")
    $link = Join-Path $desktop "reels-bot.lnk"
    if (Test-Path $link) { return }
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut($link)
    $shortcut.TargetPath = Join-Path $Root "Start reels-bot.cmd"
    $shortcut.WorkingDirectory = $Root
    $shortcut.IconLocation = "$env:SystemRoot\System32\imageres.dll,186"
    $shortcut.Description = "Start reels-bot and open its dashboard"
    $shortcut.Save()
    Say "Added a reels-bot shortcut to your desktop."
}

try {
    Write-Host "reels-bot" -ForegroundColor White
    if (Test-Dashboard) {
        Say ("reels-bot is already running at $Url" + $(if ($NoBrowser) { "." } else { ". Opening the dashboard." }))
        if (-not $NoBrowser) { Start-Process $Url }
        Start-Sleep -Seconds 2
        exit 0
    }
    Install-Tools
    Install-Packages
    Initialize-Files
    if (-not $NoShortcut) { New-DesktopShortcut }

    Step "Starting the dashboard"
    $env:REELS_BOT_HOME = $Root
    $openFlag = if ($NoBrowser) { "--no-open" } else { "--open" }
    # python -m (not reels-bot.exe) so a later package update never finds the exe locked by the dashboard.
    & $Python -m reels_bot.cli dashboard --port $Port $openFlag
    exit $LASTEXITCODE
} catch {
    Write-Host ""
    Write-Host "reels-bot could not start: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host "Fix the problem above, then double-click 'Start reels-bot' again. Finished steps are not repeated."
    Read-Host "Press Enter to close"
    exit 1
}
