$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    python -c "import struct, sys; assert sys.platform == 'win32' and struct.calcsize('P') == 8 and sys.version_info[:2] == (3, 12), 'Use 64-bit Python 3.12 on Windows'"
    if ($LASTEXITCODE -ne 0) { throw 'Windows x64 Python 3.12 is required to build Dictator.' }

    python -m venv .build-venv
    if ($LASTEXITCODE -ne 0) { throw 'Could not create the build environment.' }
    $buildPython = '.\.build-venv\Scripts\python.exe'
    & $buildPython -m pip install -r requirements-build.txt
    if ($LASTEXITCODE -ne 0) { throw 'Could not install the build dependencies.' }

    & $buildPython -m PyInstaller --noconfirm --clean --onefile --windowed --noupx --name Dictator `
        --collect-data tkinterdnd2 --add-data 'dictator_windows/recognizer.py:dictator_windows' run_dictator.py
    if ($LASTEXITCODE -ne 0) { throw 'Dictator packaging failed.' }
}
finally {
    Pop-Location
}
