@echo off
rem Double-click wrapper for deploy.sh (Windows)
setlocal
cd /d "%~dp0"

set "BASH="
where bash >nul 2>nul && set "BASH=bash"
if not defined BASH if exist "D:\Git\bin\bash.exe" set "BASH=D:\Git\bin\bash.exe"
if not defined BASH if exist "%ProgramFiles%\Git\bin\bash.exe" set "BASH=%ProgramFiles%\Git\bin\bash.exe"
if not defined BASH if exist "%ProgramFiles(x86)%\Git\bin\bash.exe" set "BASH=%ProgramFiles(x86)%\Git\bin\bash.exe"
if not defined BASH if exist "%LOCALAPPDATA%\Programs\Git\bin\bash.exe" set "BASH=%LOCALAPPDATA%\Programs\Git\bin\bash.exe"

if not defined BASH (
  echo [ERROR] bash not found. Please install Git for Windows.
  pause
  exit /b 1
)

"%BASH%" deploy.sh %*
echo.
echo Press any key to close this window...
pause >nul
