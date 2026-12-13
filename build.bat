@echo off
rem Builds "Drive Clipper" into dist\Drive Clipper and zips it. Needs Python 3.9+ on PATH.
cd /d "%~dp0"
echo [1/5] Installing build tools...
python -m pip install --upgrade pip pyinstaller pillow || goto :err
echo [2/5] Building the app...
python -m PyInstaller --noconfirm --clean --windowed --name "Drive Clipper" ^
  --icon "assets\logo.ico" --version-file version_info.txt ^
  --add-data "assets;assets" drive_clip.py || goto :err
echo [3/5] Getting ffmpeg...
if not exist ffmpeg.exe (
  if not exist ffmpeg.zip curl -L -o ffmpeg.zip https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip || goto :err
  powershell -NoProfile -Command "Expand-Archive -Force ffmpeg.zip ffmpeg_tmp; Copy-Item (Get-ChildItem ffmpeg_tmp -Recurse -Filter ffmpeg.exe | Select-Object -First 1).FullName ffmpeg.exe; Remove-Item ffmpeg_tmp -Recurse -Force" || goto :err
  if not exist ffmpeg.exe goto :err
  del ffmpeg.zip
)
copy /y ffmpeg.exe "dist\Drive Clipper\ffmpeg.exe" >nul
echo [4/5] Adding docs...
copy /y README.md "dist\Drive Clipper\" >nul
copy /y LICENSE "dist\Drive Clipper\" >nul
copy /y assets\fonts\OFL-KumbhSans.txt "dist\Drive Clipper\" >nul
echo [5/5] Zipping...
if exist "Drive-Clipper-win64.zip" del "Drive-Clipper-win64.zip"
tar -a -c -f "Drive-Clipper-win64.zip" -C dist "Drive Clipper"
echo.
echo Done: Drive-Clipper-win64.zip
pause
exit /b 0
:err
echo.
echo Build failed. Scroll up to see why.
pause
exit /b 1
