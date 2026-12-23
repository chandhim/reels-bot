<#
.SYNOPSIS
    Builds native Windows executables for reels-bot:
      - dist\reels-bot Studio.exe  (GUI desktop app, no console window)
      - dist\reels-bot.exe         (CLI executable wrapper)
    Also generates assets\reels-bot.ico and optionally creates Start Menu / Desktop shortcuts.
#>
[CmdletBinding()]
param(
    [switch]$CreateShortcuts,
    [switch]$SkipIcon
)

$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$Dist = Join-Path $Root "dist"
$Assets = Join-Path $Root "assets"
$IconPath = Join-Path $Assets "reels-bot.ico"

New-Item -ItemType Directory -Force -Path $Dist | Out-Null
New-Item -ItemType Directory -Force -Path $Assets | Out-Null

# Locate the built-in Windows .NET Framework C# compiler (no extra tools required).
$Csc = Get-ChildItem "$env:WINDIR\Microsoft.NET\Framework64" -Filter "csc.exe" -Recurse -ErrorAction SilentlyContinue |
    Select-Object -Last 1 -ExpandProperty FullName
if (-not $Csc) {
    $Csc = Get-ChildItem "$env:WINDIR\Microsoft.NET\Framework" -Filter "csc.exe" -Recurse -ErrorAction SilentlyContinue |
        Select-Object -Last 1 -ExpandProperty FullName
}
if (-not $Csc) {
    throw "Could not find Windows C# compiler (csc.exe)."
}

# 1. Generate a crisp branded ICO icon (64x64 PNG-in-ICO) matching the Admin Studio logo.
if (-not $SkipIcon -or -not (Test-Path $IconPath)) {
    Add-Type -AssemblyName System.Drawing
    $size = 64
    $bmp = New-Object System.Drawing.Bitmap($size, $size)
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $g.Clear([System.Drawing.Color]::Transparent)

    # Rounded square gradient background (#6366f1 -> #a855f7)
    $path = New-Object System.Drawing.Drawing2D.GraphicsPath
    $r = 16
    $rect = New-Object System.Drawing.Rectangle(2, 2, ($size - 4), ($size - 4))
    $path.AddArc($rect.X, $rect.Y, $r, $r, 180, 90)
    $path.AddArc($rect.Right - $r, $rect.Y, $r, $r, 270, 90)
    $path.AddArc($rect.Right - $r, $rect.Bottom - $r, $r, $r, 0, 90)
    $path.AddArc($rect.X, $rect.Bottom - $r, $r, $r, 90, 90)
    $path.CloseFigure()

    $brush = New-Object System.Drawing.Drawing2D.LinearGradientBrush(
        (New-Object System.Drawing.Point(0, 0)),
        (New-Object System.Drawing.Point($size, $size)),
        [System.Drawing.Color]::FromArgb(255, 99, 102, 241),
        [System.Drawing.Color]::FromArgb(255, 168, 85, 247)
    )
    $g.FillPath($brush, $path)

    # White play triangle centered
    $pts = @(
        (New-Object System.Drawing.PointF(24, 18)),
        (New-Object System.Drawing.PointF(47, 32)),
        (New-Object System.Drawing.PointF(24, 46))
    )
    $g.FillPolygon([System.Drawing.Brushes]::White, $pts)
    $g.Dispose()
    $brush.Dispose()
    $path.Dispose()

    # Write PNG-encoded ICO (supported natively on Windows Vista+)
    $pngStream = New-Object System.IO.MemoryStream
    $bmp.Save($pngStream, [System.Drawing.Imaging.ImageFormat]::Png)
    $pngBytes = $pngStream.ToArray()
    $pngStream.Dispose()
    $bmp.Dispose()

    $fs = [System.IO.File]::Open($IconPath, [System.IO.FileMode]::Create)
    $bw = New-Object System.IO.BinaryWriter($fs)
    $bw.Write([UInt16]0)          # Reserved
    $bw.Write([UInt16]1)          # Type: ICO
    $bw.Write([UInt16]1)          # Image count
    $bw.Write([Byte]$size)        # Width
    $bw.Write([Byte]$size)        # Height
    $bw.Write([Byte]0)            # Color palette
    $bw.Write([Byte]0)            # Reserved
    $bw.Write([UInt16]1)          # Color planes
    $bw.Write([UInt16]32)         # Bits per pixel
    $bw.Write([UInt32]$pngBytes.Length)
    $bw.Write([UInt32]22)         # Offset to PNG data
    $bw.Write($pngBytes)
    $bw.Dispose()
    $fs.Dispose()
    Write-Host "Generated icon: $IconPath"
}

$TmpDir = Join-Path $env:TEMP ("reels_bot_build_" + [Guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Force -Path $TmpDir | Out-Null

try {
    # 2. Build GUI Launcher: dist\reels-bot Studio.exe
    $StudioCs = Join-Path $TmpDir "StudioLauncher.cs"
    @'
using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

[assembly: AssemblyTitle("reels-bot Studio")]
[assembly: AssemblyDescription("Automated AI-tool Shorts/Reels Studio & Admin Dashboard")]
[assembly: AssemblyProduct("reels-bot Studio")]
[assembly: AssemblyVersion("0.1.0.0")]
[assembly: AssemblyFileVersion("0.1.0.0")]

static class StudioLauncher
{
    static string FindRoot(string startDir)
    {
        string clean = startDir.TrimEnd('\\', '/');
        string parent = Directory.GetParent(clean) != null ? Directory.GetParent(clean).FullName : clean;
        string[] candidates = new string[] { clean, parent };
        foreach (string dir in candidates)
        {
            if (File.Exists(Path.Combine(dir, "config.yaml")) &&
                File.Exists(Path.Combine(dir, ".venv", "Scripts", "pythonw.exe")))
            {
                return dir;
            }
        }
        return null;
    }

    [STAThread]
    static int Main(string[] args)
    {
        string exeDir = AppDomain.CurrentDomain.BaseDirectory;
        string root = FindRoot(exeDir);
        if (root == null)
        {
            MessageBox.Show(
                "Could not find the reels-bot installation (.venv and config.yaml).\n\n" +
                "Please run scripts\\install_app.ps1 from the project folder first.",
                "reels-bot Studio",
                MessageBoxButtons.OK,
                MessageBoxIcon.Error
            );
            return 2;
        }

        string pythonw = Path.Combine(root, ".venv", "Scripts", "pythonw.exe");
        var psi = new ProcessStartInfo
        {
            FileName = pythonw,
            Arguments = "-m reels_bot.desktop",
            WorkingDirectory = root,
            UseShellExecute = false,
            CreateNoWindow = true
        };
        psi.EnvironmentVariables["REELS_BOT_HOME"] = root;

        try
        {
            Process.Start(psi);
            return 0;
        }
        catch (Exception ex)
        {
            MessageBox.Show(
                "Failed to launch reels-bot Studio:\n\n" + ex.Message,
                "reels-bot Studio",
                MessageBoxButtons.OK,
                MessageBoxIcon.Error
            );
            return 1;
        }
    }
}
'@ | Set-Content -Path $StudioCs -Encoding UTF8

    $StudioExe = Join-Path $Dist "reels-bot Studio.exe"
    & $Csc /nologo /optimize+ /target:winexe "/win32icon:$IconPath" /r:System.Windows.Forms.dll "/out:$StudioExe" $StudioCs
    if ($LASTEXITCODE -ne 0) { throw "Failed to compile reels-bot Studio.exe" }
    Write-Host "Built GUI executable: $StudioExe"

    # 3. Build CLI Wrapper: dist\reels-bot.exe
    $CliCs = Join-Path $TmpDir "CliLauncher.cs"
    @'
using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Text;

[assembly: AssemblyTitle("reels-bot CLI")]
[assembly: AssemblyDescription("Command-line interface for reels-bot")]
[assembly: AssemblyProduct("reels-bot")]
[assembly: AssemblyVersion("0.1.0.0")]
[assembly: AssemblyFileVersion("0.1.0.0")]

static class CliLauncher
{
    static string FindRoot(string startDir)
    {
        string clean = startDir.TrimEnd('\\', '/');
        string parent = Directory.GetParent(clean) != null ? Directory.GetParent(clean).FullName : clean;
        string[] candidates = new string[] { clean, parent };
        foreach (string dir in candidates)
        {
            if (File.Exists(Path.Combine(dir, "config.yaml")) &&
                File.Exists(Path.Combine(dir, ".venv", "Scripts", "python.exe")))
            {
                return dir;
            }
        }
        return null;
    }

    static string QuoteArg(string arg)
    {
        if (string.IsNullOrEmpty(arg)) return "\"\"";
        if (arg.IndexOfAny(new char[] { ' ', '\t', '"' }) < 0) return arg;
        var sb = new StringBuilder();
        sb.Append('"');
        int backslashes = 0;
        foreach (char c in arg)
        {
            if (c == '\\') { backslashes++; }
            else if (c == '"') { sb.Append('\\', backslashes * 2 + 1); sb.Append('"'); backslashes = 0; }
            else { sb.Append('\\', backslashes); sb.Append(c); backslashes = 0; }
        }
        sb.Append('\\', backslashes * 2);
        sb.Append('"');
        return sb.ToString();
    }

    static int Main(string[] args)
    {
        string exeDir = AppDomain.CurrentDomain.BaseDirectory;
        string root = FindRoot(exeDir);
        if (root == null)
        {
            Console.Error.WriteLine("Error: Could not locate reels-bot (.venv and config.yaml). Run scripts\\install_app.ps1.");
            return 2;
        }

        string python = Path.Combine(root, ".venv", "Scripts", "python.exe");
        var argBuilder = new StringBuilder("-m reels_bot.cli");
        foreach (string a in args)
        {
            argBuilder.Append(' ');
            argBuilder.Append(QuoteArg(a));
        }

        var psi = new ProcessStartInfo
        {
            FileName = python,
            Arguments = argBuilder.ToString(),
            WorkingDirectory = root,
            UseShellExecute = false
        };
        psi.EnvironmentVariables["REELS_BOT_HOME"] = root;

        using (var proc = Process.Start(psi))
        {
            proc.WaitForExit();
            return proc.ExitCode;
        }
    }
}
'@ | Set-Content -Path $CliCs -Encoding UTF8

    $CliExe = Join-Path $Dist "reels-bot.exe"
    & $Csc /nologo /optimize+ /target:exe "/win32icon:$IconPath" "/out:$CliExe" $CliCs
    if ($LASTEXITCODE -ne 0) { throw "Failed to compile reels-bot.exe" }
    Write-Host "Built CLI executable: $CliExe"

    # 4. Optional Desktop + Start Menu Shortcuts
    if ($CreateShortcuts) {
        $Wsh = New-Object -ComObject WScript.Shell
        $Targets = @(
            (Join-Path ([Environment]::GetFolderPath("Desktop")) "reels-bot Studio.lnk"),
            (Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\reels-bot Studio.lnk")
        )
        foreach ($lnkPath in $Targets) {
            $sc = $Wsh.CreateShortcut($lnkPath)
            $sc.TargetPath = $StudioExe
            $sc.WorkingDirectory = $Root
            $sc.IconLocation = "$IconPath,0"
            $sc.Description = "Launch reels-bot Studio Admin Dashboard"
            $sc.Save()
            Write-Host "Created shortcut: $lnkPath"
        }
    }
}
finally {
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $TmpDir
}
