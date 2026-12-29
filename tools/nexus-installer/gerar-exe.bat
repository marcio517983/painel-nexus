@echo off
rem Gera dist\NexusInstaller.exe no Windows (requer Python 3.11+ instalado).
setlocal
cd /d %~dp0
python -m pip install --upgrade pip
python -m pip install -r requirements.txt pyinstaller
python -m PyInstaller --noconfirm nexus-installer.spec
echo.
echo Pronto: dist\NexusInstaller.exe
pause
