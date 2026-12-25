$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

$PyExe = "C:\Users\11414\AppData\Local\Programs\Python\Python313\python.exe"
if (-not (Test-Path $PyExe)) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if (-not $cmd) { throw "未找到 Python 解释器" }
    $PyExe = $cmd.Source
}

$Iscc = Get-ChildItem "$env:LOCALAPPDATA\Programs\Inno Setup*","${env:ProgramFiles(x86)}\Inno Setup*","$env:ProgramFiles\Inno Setup*" -Filter "ISCC.exe" -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty FullName
if (-not $Iscc) {
    throw "未找到 Inno Setup (ISCC.exe)，请先安装：winget install JRSoftware.InnoSetup"
}

$YtDlpSrc = Join-Path (Split-Path -Parent $Root) "tools\yt-dlp\yt-dlp.exe"
if (-not (Test-Path $YtDlpSrc)) {
    $cmd = Get-Command yt-dlp -ErrorAction SilentlyContinue
    if (-not $cmd) { throw "未找到 yt-dlp.exe" }
    $YtDlpSrc = $cmd.Source
}

$FfmpegCmd = Get-Command ffmpeg -ErrorAction SilentlyContinue
if (-not $FfmpegCmd) { throw "未找到 ffmpeg.exe" }
$FfmpegSrc = $FfmpegCmd.Source

$NodeCmd = Get-Command node -ErrorAction SilentlyContinue
if (-not $NodeCmd) {
    if (Test-Path "D:\software\nodejs\node.exe") { $NodeSrc = "D:\software\nodejs\node.exe" }
    else { throw "未找到 node.exe" }
} else {
    $NodeSrc = $NodeCmd.Source
}

Write-Host "==> 1/4 清理旧构建产物..." -ForegroundColor Cyan
foreach ($d in @("build", "staging", "dist")) {
    $p = Join-Path $Root $d
    if (Test-Path $p) { Remove-Item -Recurse -Force $p }
}
New-Item -ItemType Directory -Force -Path (Join-Path $Root "staging") | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $Root "dist") | Out-Null

Write-Host "==> 2/4 使用 PyInstaller 打包桌面程序..." -ForegroundColor Cyan
& $PyExe -m PyInstaller `
    --noconfirm `
    --clean `
    --onedir `
    --windowed `
    --name "yt-dlp Studio" `
    --icon (Join-Path $Root "assets\app.ico") `
    --add-data "$(Join-Path $Root 'public');public" `
    --add-data "$(Join-Path $Root 'assets');assets" `
    --distpath (Join-Path $Root "staging") `
    --workpath (Join-Path $Root "build") `
    --specpath (Join-Path $Root "build") `
    (Join-Path $Root "desktop_app.py")

if ($LASTEXITCODE -ne 0) { throw "PyInstaller 打包失败" }

$AppDir = Join-Path $Root "staging\yt-dlp Studio"
$StagingApp = Join-Path $Root "staging\app"
Rename-Item -Path $AppDir -NewName "app"

Write-Host "==> 3/4 收集内置依赖 (yt-dlp / ffmpeg / node)..." -ForegroundColor Cyan
$BinDir = Join-Path $StagingApp "bin"
New-Item -ItemType Directory -Force -Path $BinDir | Out-Null
Copy-Item -Path $YtDlpSrc -Destination (Join-Path $BinDir "yt-dlp.exe") -Force
Copy-Item -Path $FfmpegSrc -Destination (Join-Path $BinDir "ffmpeg.exe") -Force
Copy-Item -Path $NodeSrc -Destination (Join-Path $BinDir "node.exe") -Force

# 隐私安全检查：确保绝不包含任何个人 Cookie 或配置
$Sensitive = Get-ChildItem -Path $StagingApp -Recurse -File | Where-Object {
    $_.Name -match "cookie" -or $_.Name -eq "config.json"
}
if ($Sensitive) {
    $Sensitive | ForEach-Object { Write-Error "检测到敏感文件: $($_.FullName)" }
    throw "构建中止：打包目录中包含敏感文件！"
}

Write-Host "==> 4/4 使用 Inno Setup 编译安装向导..." -ForegroundColor Cyan
& $Iscc (Join-Path $Root "installer\yt-dlp-studio.iss")
if ($LASTEXITCODE -ne 0) { throw "Inno Setup 编译失败" }

$SetupExe = Join-Path $Root "dist\yt-dlp-Studio-Setup-1.0.0.exe"
$Info = Get-Item $SetupExe
Write-Host ""
Write-Host "打包完成！" -ForegroundColor Green
Write-Host "安装包路径: $($Info.FullName)"
Write-Host ("安装包大小: {0:N1} MB" -f ($Info.Length / 1MB))
