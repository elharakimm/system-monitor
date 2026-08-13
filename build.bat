@echo off
REM Build SystemMonitor.exe (single file, no console window)
python -m pip install -r requirements.txt || goto :error
python -m pip install pyinstaller || goto :error
pyinstaller --onefile --noconsole --name SystemMonitor system_monitor.py || goto :error
echo.
echo Built: dist\SystemMonitor.exe
pause
exit /b 0
:error
echo Build failed.
pause
exit /b 1
