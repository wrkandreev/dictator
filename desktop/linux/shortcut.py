#!/usr/bin/env python3
"""Install a per-user launcher next to an unpacked Dictator installation."""

import os
import shutil
import subprocess
from pathlib import Path


APP_ID = "io.github.wrkandreev.dictator"


def launcher(executable, icon):
    # Desktop Entry files unescape string values before parsing Exec quoting.
    path = str(executable)
    if any(c in path for c in "\n\r\t"):
        raise ValueError("Путь к приложению содержит перенос строки или табуляцию.")
    for char in ('\\', '"', '$', '`'):
        path = path.replace(char, '\\' + char)
    # GIO checks the executable path before expanding %% to a literal percent.
    prefix = "/usr/bin/env " if "%" in path else ""
    path = path.replace("\\", "\\\\").replace("%", "%%")
    icon = str(icon).replace("\\", "\\\\")
    return f"""[Desktop Entry]
Type=Application
Name=Dictator
Comment=Transcribe videos and meetings
Comment[ru]=Расшифровка видео и встреч
Exec={prefix}"{path}"
Icon={icon}
StartupWMClass=Dictator
Terminal=false
Categories=AudioVideo;Audio;
"""


def main():
    folder = Path(__file__).resolve().parent
    executable = folder / "Dictator"
    icon = folder / "_internal/dictator_desktop/icons/app.png"
    if not executable.is_file() or not icon.is_file():
        raise SystemExit("Распакуйте папку Dictator целиком.")
    home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    target = home / "applications" / f"{APP_ID}.desktop"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(launcher(executable, icon), encoding="utf-8")
    # Nautilus uses file metadata for the unpacked executable, separately from
    # the desktop entry used by GNOME Shell and the application menu.
    if gio := shutil.which("gio"):
        try:
            subprocess.run([gio, "set", str(executable), "metadata::custom-icon", icon.as_uri()],
                           timeout=3, stderr=subprocess.DEVNULL, check=False)
        except (OSError, subprocess.TimeoutExpired):
            pass
    print(f"Dictator добавлен в меню приложений. Ярлык сохранён в {target}")


if __name__ == "__main__":
    main()
