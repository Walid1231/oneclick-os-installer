@echo off
REM build_exe.bat - Build OneClickOSInstaller.exe on YOUR Windows PC.
REM (GitHub builds it automatically too; this is only for local builds.)
REM Run it from the project folder:  build_exe.bat

REM 1. Install the tools (PySide6 for the window, PyInstaller for the .exe).
python -m pip install -r requirements-build.txt || goto :error

REM 2. Run the tests first, so a broken version never becomes an .exe.
python -m unittest || goto :error

REM 3. Pack everything into one .exe without a console window (--windowed).
python -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name OneClickOSInstaller ^
  --hidden-import oneclick.detector.windows ^
  --hidden-import oneclick.detector.linux ^
  oneclick_app.py || goto :error

echo.
echo Done: dist\OneClickOSInstaller.exe
goto :eof

:error
echo.
echo Build failed - see the messages above.
exit /b 1
