# Build a Windows x64 portable release using an installed PyInstaller.
param([string]$Python = "python", [string]$OutputDir = "dist")
$ErrorActionPreference = "Stop"
Push-Location $PSScriptRoot
try {
    & $Python -c "import PyInstaller, tkinter, cryptography; import struct; assert struct.calcsize('P') == 8, '64-bit Python is required'"
    if ($LASTEXITCODE -ne 0) { throw "Install 64-bit Python with tkinter, requirements.txt and PyInstaller (python -m pip install -r requirements.txt pyinstaller==6.21.0)." }
    $appIcon = Join-Path $PSScriptRoot "assets/app.ico"
    $pausedIcon = Join-Path $PSScriptRoot "assets/app-paused.ico"
    & $Python -m PyInstaller --noconfirm --clean --onefile --windowed --name AI-quota-ring --icon $appIcon --add-data "$appIcon;assets" --add-data "$pausedIcon;assets" --specpath build --workpath build/work --distpath $OutputDir widget.py
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed." }

    $release = Join-Path $OutputDir "AI-quota-ring-Windows-x64"
    New-Item -ItemType Directory -Path $release -Force | Out-Null
    # Explicit allowlist: never copy login files, user settings or caches.
    Copy-Item -LiteralPath (Join-Path $OutputDir "AI-quota-ring.exe"), "install.ps1", "install.cmd", "README.md", "LICENSE" -Destination $release -Force
    $docs = Join-Path $release "docs"
    New-Item -ItemType Directory -Path $docs -Force | Out-Null
    Copy-Item -LiteralPath "docs/taskbar.png", "docs/panel.png" -Destination $docs -Force
    $archive = Join-Path $OutputDir "AI-quota-ring-Windows-x64.zip"
    Compress-Archive -LiteralPath $release -DestinationPath $archive -Force
    $hash = Get-FileHash -LiteralPath $archive -Algorithm SHA256
    "$($hash.Hash.ToLower())  $([IO.Path]::GetFileName($archive))" | Set-Content -LiteralPath "$archive.sha256" -Encoding ascii
    Write-Host "Release: $archive"
} finally {
    Pop-Location
}
