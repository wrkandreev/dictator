import os
import subprocess
import sys
from pathlib import Path

from dictator_desktop import APP_ID, VERSION


assets = Path(SPECPATH).parent / "assets"
keyring_backend = {"win32": "Windows", "linux": "SecretService", "darwin": "macOS"}[sys.platform]
data = [
    (f"dictator_desktop/{name}", "dictator_desktop")
    for name in ("recognizer.py", "glossary.py", "default_it_glossary.json", "meeting_capture.py", "speaker_worker.py")
]
data.extend([("dictator_desktop/icons", "dictator_desktop/icons"), ("licenses", "licenses")])
binaries = []
if sys.platform == "darwin":
    module = Path(SPECPATH) / "build" / "macos" / "libDictatorAudio.dylib"
    module.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([
        "xcrun", "clang++", "-std=c++17", "-fobjc-arc", "-O2", "-mmacosx-version-min=14.0",
        "-dynamiclib", str(Path(SPECPATH) / "macos" / "Capture.mm"),
        "-framework", "CoreAudio", "-framework", "AVFoundation", "-framework", "Foundation",
        "-install_name", "@rpath/" + module.name, "-o", str(module),
    ], check=True)
    binaries.append((str(module), "."))
analysis = Analysis(
    ["run_dictator.py"],
    binaries=binaries,
    datas=data,
    hiddenimports=[f"keyring.backends.{keyring_backend}"],
)
pyz = PYZ(analysis.pure)
exe = EXE(
    pyz, analysis.scripts, [],
    name="Dictator", console=False, exclude_binaries=True, upx=False,
    icon=str(assets / "AppIcon.ico") if sys.platform == "win32" else None,
    codesign_identity=os.environ.get("DICTATOR_CODESIGN_IDENTITY") if sys.platform == "darwin" else None,
)
collection = COLLECT(exe, analysis.binaries, analysis.datas, name="Dictator", upx=False)
if sys.platform == "darwin":
    app = BUNDLE(
        collection, name="Dictator.app", bundle_identifier=APP_ID,
        icon=str(assets / "AppIcon.icns"), version=VERSION,
        info_plist={
            "CFBundleVersion": VERSION,
            "NSMicrophoneUsageDescription": "Dictator записывает ваш голос во время встречи для создания стенограммы.",
            "NSAudioCaptureUsageDescription": "Dictator записывает звук звонка с Mac для создания стенограммы встречи.",
        },
    )
