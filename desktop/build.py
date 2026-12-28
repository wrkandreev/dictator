import os
import subprocess
import sys
import venv
from pathlib import Path


ROOT = Path(__file__).resolve().parent


def main() -> None:
    environment = ROOT / ".build-venv"
    python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not python.is_file():
        venv.EnvBuilder(with_pip=True).create(environment)
    subprocess.run([str(python), "-m", "pip", "install", "-r", "requirements-build.txt"], cwd=ROOT, check=True)
    keyring_backend = {"win32": "Windows", "linux": "SecretService", "darwin": "macOS"}[sys.platform]
    subprocess.run([
        str(python), "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir", "--windowed",
        "--hidden-import", f"keyring.backends.{keyring_backend}",
        "--noupx", "--name", "Dictator", "--osx-bundle-identifier", "io.github.wrkandreev.dictator",
        "--add-data", "dictator_desktop/recognizer.py:dictator_desktop",
        "--add-data", "dictator_desktop/glossary.py:dictator_desktop",
        "--add-data", "dictator_desktop/default_it_glossary.json:dictator_desktop",
        "--add-data", "dictator_desktop/icons:dictator_desktop/icons",
        "--add-data", "dictator_desktop/meeting_capture.py:dictator_desktop",
        "--add-data", "dictator_desktop/speaker_worker.py:dictator_desktop",
        "--add-data", "licenses:licenses", "run_dictator.py",
    ], cwd=ROOT, check=True)


if __name__ == "__main__":
    main()
