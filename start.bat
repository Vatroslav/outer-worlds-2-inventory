@echo off
rem The Outer Worlds 2 inventory: waits in the background for the game, then opens the window.
rem ASCII and CRLF only: cmd misreads UTF-8 characters and lines without CR.
cd /d "%~dp0"
python -c "import kraken_decompressor, PIL, webview, winocr" 2>nul
if errorlevel 1 (
    echo Installing missing packages...
    python -m pip install --user -r requirements.txt
)
start "" pythonw app.py --watch
