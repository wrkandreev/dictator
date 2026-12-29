import os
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
analysis = Analysis(
    ["run_dictator.py"],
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
        info_plist={"CFBundleVersion": VERSION},
    )
