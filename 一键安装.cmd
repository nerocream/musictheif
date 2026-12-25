@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul
title 音乐小偷 - 安装
set "ZIP_CHECK="
if /i "%~1"=="--check" set "ZIP_CHECK=--check"
if not defined LOCALAPPDATA goto :error
if not exist "%~dp0scripts\install_windows.py" goto :extract
if not exist "%~dp0app\gui.py" goto :extract
if not exist "%~dp0config\components.json" goto :extract
if /i "%PROCESSOR_ARCHITECTURE%"=="AMD64" goto :amd64
if /i "%PROCESSOR_ARCHITEW6432%"=="AMD64" goto :amd64
echo 需要 Windows 10 或 11 x64。
goto :error

:amd64
set "MT_HOME=%LOCALAPPDATA%\Programs\MusicTheif"
set "MT_UV=%MT_HOME%\bootstrap\uv.exe"
set "UV_PYTHON_INSTALL_DIR=%MT_HOME%\python"
set "MT_PY=%UV_PYTHON_INSTALL_DIR%\cpython-3.11.18-windows-x86_64-none\python.exe"
set "UV_CACHE_DIR=%MT_HOME%\cache"
set "UV_NO_CONFIG=1"
set "UV_NO_PROGRESS=1"
set "UV_HTTP_TIMEOUT=120"
set "UV_HTTP_RETRIES=3"
set "UV_SYSTEM_CERTS=1"
set "UV_PYTHON_PREFERENCE=only-managed"
set "UV_OFFLINE="
set "UV_INDEX="
set "UV_INDEX_URL="
set "UV_EXTRA_INDEX_URL="
set "UV_DEFAULT_INDEX="
set "UV_FIND_LINKS="
set "UV_PYTHON_INSTALL_MIRROR="
set "UV_PYTHON_DOWNLOADS_JSON_URL="
set "VIRTUAL_ENV="
set "PYTHONHOME="
set "PYTHONPATH="
echo 音乐小偷 ^| Windows x64
echo 首次安装需要联网并下载数 GB 文件。请保留此窗口，完成后可离线使用本地制谱。
echo 完整模型组合限非商业研究。各组件的许可见 THIRD_PARTY.md。
echo.
echo [1/6] 准备独立运行环境...
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -NonInteractive -Command ^
  "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue';" ^
  "function Get-MusicDigest($path) { $s=[IO.File]::OpenRead($path); $hash=[Security.Cryptography.SHA256]::Create(); try { [BitConverter]::ToString($hash.ComputeHash($s)).Replace('-','') } finally { $s.Dispose(); $hash.Dispose() } };" ^
  "$file=$env:MT_UV; $dir=Split-Path -Parent $file; [void][IO.Directory]::CreateDirectory($dir);" ^
  "$sha='6f6a56ca3972fb9cee588969bb47ae8578c8a19e484eb3cb6bea3aeaca8f4646';" ^
  "if (!(Test-Path -LiteralPath $file)) {" ^
  "  [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12;" ^
  "  $tmp=Join-Path $dir ([guid]::NewGuid().ToString()); [void][IO.Directory]::CreateDirectory($tmp);" ^
  "  $archive=Join-Path $tmp 'uv.whl'; $exe=Join-Path $tmp 'uv.exe';" ^
  "  $url='https://files.pythonhosted.org/packages/bf/58/06a44d31faa6c149eb8ff52b5f8788a1a7ab49a99600d648c49c96d0f53d/uv-0.14.0-py3-none-win_amd64.whl';" ^
  "  try {" ^
  "    Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $archive -TimeoutSec 180;" ^
  "    if ((Get-MusicDigest $archive) -ne 'bf2aa77b0798ddc74520593c4a89f37deca603761eec08a792587a934f42ecb3') {throw 'uv archive SHA-256 mismatch'};" ^
  "    Add-Type -AssemblyName System.IO.Compression.FileSystem; $z=[IO.Compression.ZipFile]::OpenRead($archive);" ^
  "    try { [IO.Compression.ZipFileExtensions]::ExtractToFile($z.GetEntry('uv-0.14.0.data/scripts/uv.exe'), $exe) } finally { $z.Dispose() };" ^
  "    if ((Get-MusicDigest $exe) -ne $sha) {throw 'uv SHA-256 mismatch'};" ^
  "    [IO.File]::Move($exe,$file)" ^
  "  } finally { [IO.File]::Delete($archive); [IO.File]::Delete($exe); [IO.Directory]::Delete($tmp) }" ^
  "}; if ((Get-MusicDigest $file) -ne $sha) {throw 'uv SHA-256 mismatch'}"
if errorlevel 1 goto :error
if exist "%MT_PY%" goto :setup
"%MT_UV%" python install --no-bin --no-registry 3.11.18
if errorlevel 1 goto :error

:setup
"%MT_PY%" -I -B -u -X utf8 "%~dp0scripts\install_windows.py" %ZIP_CHECK%
if errorlevel 1 goto :error
exit /b 0

:extract
echo 请先将整个 ZIP 全部解压，再双击「一键安装.cmd」。
:error
echo 安装未完成。请检查网络、磁盘空间或上方提示，然后重新运行。详见 docs\INSTALL.md。
if not defined ZIP_CHECK pause
exit /b 1
