"""Package the verified Linux distribution for the desktop application menu."""

import shutil
import subprocess
import tempfile
from pathlib import Path

from dictator_desktop import VERSION
from linux.shortcut import APP_ID, launcher


DIST = Path(__file__).resolve().parent / "dist"


def main():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        target = root / "opt/Dictator"
        shutil.copytree(DIST / "Dictator", target, symlinks=True, ignore=shutil.ignore_patterns("install-shortcut"))
        icons = root / "usr/share/icons/hicolor/256x256/apps"
        icons.mkdir(parents=True)
        shutil.copyfile(target / "_internal/dictator_desktop/icons/app.png", icons / f"{APP_ID}.png")
        applications = root / "usr/share/applications"
        applications.mkdir()
        (applications / f"{APP_ID}.desktop").write_text(launcher("/opt/Dictator/Dictator", APP_ID), encoding="utf-8")
        (root / "DEBIAN").mkdir()
        (root / "DEBIAN/control").write_text(f"""Package: tenzum-dictator
Version: {VERSION}
Architecture: amd64
Maintainer: Dictator <wrkandreev@users.noreply.github.com>
Section: sound
Priority: optional
Depends: libc6 (>= 2.35), libegl1, libgl1, libpulse0, libxkbcommon-x11-0, libxcb-cursor0, libxcb-icccm4, libxcb-keysyms1, libxcb-shape0
Description: Local Russian speech transcription for videos and meetings
""", encoding="utf-8")
        root.chmod(0o755)
        subprocess.run(["dpkg-deb", "--root-owner-group", "-Zgzip", "--build", str(root),
                        str(DIST / "Dictator-Linux-x64.deb")], check=True)


if __name__ == "__main__":
    main()
