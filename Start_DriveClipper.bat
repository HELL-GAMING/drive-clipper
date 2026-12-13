@echo off
cd /d "%~dp0"
where pythonw >nul 2>nul && (start "" pythonw drive_clip.py & exit /b)
where pyw >nul 2>nul && (start "" pyw drive_clip.py & exit /b)
python drive_clip.py
pause
