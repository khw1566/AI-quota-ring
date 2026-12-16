# Install for the current user, register at sign-in and launch now.
param([switch]$Uninstall, [switch]$NoLaunch)
$ErrorActionPreference = "Stop"
$dir = $PSScriptRoot
$startup = [Environment]::GetFolderPath("Startup")
$lnk = Join-Path $startup "AI quota-ring.lnk"
$installedDir = Join-Path ([Environment]::GetFolderPath("LocalApplicationData")) "Programs\AI-quota-ring"
$installedExe = Join-Path $installedDir "AI-quota-ring.exe"

function Stop-Widget([string[]]$Paths) {
    Get-CimInstance Win32_Process -Filter "Name = 'AI-quota-ring.exe' OR Name like 'python%'" |
        Where-Object { ($_.ExecutablePath -in $Paths) -or ($_.CommandLine -like "*$dir*widget.py*") } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force; Wait-Process -Id $_.ProcessId -Timeout 10 -ErrorAction SilentlyContinue }
    Start-Sleep -Milliseconds 500   # 파일 잠금이 풀릴 때까지
}

if ($Uninstall) {
    Stop-Widget @($installedExe, (Join-Path $dir "AI-quota-ring.exe"))
    if (Test-Path -LiteralPath $lnk) { Remove-Item -LiteralPath $lnk }
    Write-Host "Removed from startup. Installed files and user settings are preserved."
    return
}

$exe = Join-Path $dir "AI-quota-ring.exe"
if (-not (Test-Path -LiteralPath $exe)) {
    # Support running this script directly from the source checkout.
    $candidates = @(
        (Join-Path $dir "dist\tray-controls\AI-quota-ring.exe"),
        (Join-Path $dir "dist\claude-desktop-fix\AI-quota-ring.exe"),
        (Join-Path $dir "dist\AI-quota-ring.exe")
    ) | Where-Object { Test-Path -LiteralPath $_ } | ForEach-Object { Get-Item -LiteralPath $_ }
    $newest = $candidates | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if ($newest) { $exe = $newest.FullName }
}

$launchArgs = $null
if (Test-Path -LiteralPath $exe) {
    Stop-Widget @($installedExe, $exe)
    New-Item -ItemType Directory -Path $installedDir -Force | Out-Null
    if ([IO.Path]::GetFullPath($exe) -ne [IO.Path]::GetFullPath($installedExe)) {
        Copy-Item -LiteralPath $exe -Destination $installedExe -Force
    }
    foreach ($name in @("install.ps1", "install.cmd")) {
        $from = Join-Path $dir $name
        $to = Join-Path $installedDir $name
        if ((Test-Path -LiteralPath $from) -and ([IO.Path]::GetFullPath($from) -ne [IO.Path]::GetFullPath($to))) {
            Copy-Item -LiteralPath $from -Destination $to -Force
        }
    }
    $target = $installedExe
    $workingDir = $installedDir
} else {
    if (-not (Test-Path -LiteralPath (Join-Path $dir "widget.py"))) {
        throw "AI-quota-ring.exe was not found. Extract the complete release ZIP first."
    }
    $target = (Get-Command pyw -ErrorAction SilentlyContinue).Source
    if (-not $target -or $target -like "*WindowsApps*") {
        $py = & python -c "import sys; print(sys.executable)" 2>$null
        if ($py) { $target = Join-Path (Split-Path $py) "pythonw.exe" }
    }
    if (-not $target -or -not (Test-Path -LiteralPath $target)) {
        throw "Python 3.10+ (with tkinter) is required for a source installation."
    }
    $launchArgs = "`"$dir\widget.py`""
    $workingDir = $dir
    Stop-Widget @()
}

New-Item -ItemType Directory -Path $startup -Force | Out-Null
$sh = New-Object -ComObject WScript.Shell
$s = $sh.CreateShortcut($lnk)
$s.TargetPath = $target
$s.Arguments = if ($launchArgs) { $launchArgs } else { "" }
$s.WorkingDirectory = $workingDir
$s.Description = "AI quota-ring taskbar widget"
$s.Save()

# Reinstallation explicitly enables this app if Task Manager disabled it.
$approved = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\StartupFolder"
if (Test-Path -LiteralPath $approved) {
    $entry = Get-ItemProperty -LiteralPath $approved -Name "AI quota-ring.lnk" -ErrorAction SilentlyContinue
    if ($entry) { Remove-ItemProperty -LiteralPath $approved -Name "AI quota-ring.lnk" }
}

if (-not $NoLaunch) {
    $startParams = @{ FilePath = $target; WorkingDirectory = $workingDir; WindowStyle = "Hidden" }
    if ($launchArgs) { $startParams.ArgumentList = $launchArgs }
    Start-Process @startParams
}
Write-Host "Installed: $target"
Write-Host "Run at sign-in: $lnk"
