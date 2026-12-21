@echo off
rem Builds Glimpse.exe (dist\Glimpse) and the installer (output\Glimpse-Setup-*.exe).
rem Needs: Python 3.14 (py launcher) and Inno Setup 6.
setlocal
cd /d "%~dp0"

if not exist ".buildenv\Scripts\python.exe" (
  echo Creating build environment...
  py -3.14 -m venv .buildenv || goto :fail
  ".buildenv\Scripts\python.exe" -m pip install --upgrade pip || goto :fail
  ".buildenv\Scripts\python.exe" -m pip install -r requirements-build.txt || goto :fail
)

echo.
echo [1/2] Packaging the app with PyInstaller...
".buildenv\Scripts\pyinstaller.exe" Glimpse.spec --noconfirm --clean || goto :fail

echo.
echo [2/2] Building the installer with Inno Setup...
set "ISCC="
for %%P in ("%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" "%ProgramFiles%\Inno Setup 6\ISCC.exe") do (
  if exist %%P set "ISCC=%%~P"
)
if not defined ISCC (
  echo Inno Setup 6 was not found. Install it from https://jrsoftware.org/isinfo.php
  echo or run:  winget install JRSoftware.InnoSetup
  goto :fail
)
"%ISCC%" /Q Glimpse.iss || goto :fail

echo.
echo Done. Installer:
dir /b output\Glimpse-Setup-*.exe
exit /b 0

:fail
echo.
echo BUILD FAILED
exit /b 1
