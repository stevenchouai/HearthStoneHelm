@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set "SKIP_ELEVATE=0"
for %%A in (%*) do (
  if /i "%%~A"=="-NoElevate" set "SKIP_ELEVATE=1"
  if /i "%%~A"=="--no-elevate" set "SKIP_ELEVATE=1"
)
if "%SKIP_ELEVATE%"=="0" (
  net session >nul 2>&1
  if %errorlevel% neq 0 (
    echo [提示] 正在请求管理员权限，请在系统弹窗中点击「是」...
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    if %errorlevel% equ 0 exit /b 0
    echo [警告] 未获取管理员权限，将以普通权限继续启动（部分点击或启动盒子操作可能受限）。
  )
)

if not exist "node_modules\electron\dist\electron.exe" (
  echo Install the desktop dependencies before launching.
  pause
  exit /b 1
)
if not exist "web-dist\index.html" (
  echo Build the desktop UI first.
  pause
  exit /b 1
)
start "" "node_modules\electron\dist\electron.exe" . %*
