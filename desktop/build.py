import os
import subprocess
import sys
import venv
from pathlib import Path
from shutil import copy2


ROOT = Path(__file__).resolve().parent


def main() -> None:
    environment = ROOT / ".build-venv"
    python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not python.is_file():
        venv.EnvBuilder(with_pip=True).create(environment)
    subprocess.run([str(python), "-m", "pip", "install", "-r", "requirements-build.txt"], cwd=ROOT, check=True)
    subprocess.run([
        str(python), "-m", "PyInstaller", "--noconfirm", "--clean", "desktop.spec",
    ], cwd=ROOT, check=True)
    if sys.platform == "darwin":
        subprocess.run(["codesign", "--verify", "--deep", "--strict", "dist/Dictator.app"], cwd=ROOT, check=True)
    if sys.platform == "linux":
        shortcut = ROOT / "dist" / "Dictator" / "install-shortcut"
        copy2(ROOT / "linux" / "shortcut.py", shortcut)
        shortcut.chmod(0o755)


if __name__ == "__main__":
    main()
