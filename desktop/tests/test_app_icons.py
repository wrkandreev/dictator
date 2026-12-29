import plistlib
import struct
import sys
import unittest
from pathlib import Path

from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from dictator_desktop import APP_ID, VERSION
from dictator_desktop.ui import application_icon
from linux.shortcut import APP_ID as LAUNCHER_ID, launcher


ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT.parent / "assets"
PNG = ROOT / "dictator_desktop/icons/app.png"
EXE = ROOT / "dist/Dictator/Dictator.exe"
APP = ROOT / "dist/Dictator.app"


def windows_icons():
    data = (ASSETS / "AppIcon.ico").read_bytes()
    _, kind, count = struct.unpack_from("<HHH", data)
    assert kind == 1
    result = {}
    for pos in range(count):
        size, height, _, _, _, _, length, offset = struct.unpack_from("<BBBBHHII", data, 6 + 16 * pos)
        assert size == height
        result[size or 256] = data[offset:offset + length]
    return result


class IconTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_application_icon_and_platform_resources(self):
        png = PNG.read_bytes()
        self.assertIn(png, (ASSETS / "AppIcon.icns").read_bytes())
        self.assertEqual(LAUNCHER_ID, APP_ID)
        self.assertEqual(QImage(str(PNG)).width(), 256)
        for size in (16, 24, 32, 48, 64, 128, 256):
            self.assertIn(size, windows_icons())
            pixmap = application_icon().pixmap(size)
            self.assertFalse(pixmap.isNull())
            self.assertTrue(pixmap.hasAlphaChannel())

    def test_launcher_escapes_paths(self):
        entry = launcher('/home/user/50% "новая версия"/Dictator', '/home/user/50% новая версия/app.png')
        self.assertIn('Exec=/usr/bin/env "/home/user/50%% ', entry)
        self.assertIn('Exec="/opt/Dictator/Dictator"', launcher('/opt/Dictator/Dictator', APP_ID))
        self.assertIn('Icon=/home/user/50% новая версия/app.png', entry)
        self.assertIn('StartupWMClass=Dictator', entry)
        with self.assertRaises(ValueError):
            launcher('/tmp/dir\nExec=invalid', 'icon')

    @unittest.skipUnless(sys.platform == "win32" and EXE.is_file(), "Requires a Windows build")
    def test_exe_contains_every_icon_image(self):
        import pefile

        with pefile.PE(str(EXE)) as binary:
            resources = {resource.id: resource.directory.entries for resource in binary.DIRECTORY_ENTRY_RESOURCE.entries}
            self.assertIn(pefile.RESOURCE_TYPE["RT_GROUP_ICON"], resources)
            images = []
            for entry in resources[pefile.RESOURCE_TYPE["RT_ICON"]]:
                item = entry.directory.entries[0].data.struct
                images.append(binary.get_data(item.OffsetToData, item.Size))
            self.assertCountEqual(images, windows_icons().values())

    @unittest.skipUnless(sys.platform == "darwin" and APP.is_dir(), "Requires a macOS build")
    def test_mac_bundle(self):
        contents = APP / "Contents"
        info = plistlib.loads((contents / "Info.plist").read_bytes())
        self.assertEqual(info["CFBundleIdentifier"], APP_ID)
        self.assertEqual(info["CFBundleShortVersionString"], VERSION)
        self.assertEqual(info["CFBundleVersion"], VERSION)
        self.assertTrue(info["NSMicrophoneUsageDescription"])
        self.assertTrue(info["NSAudioCaptureUsageDescription"])
        self.assertTrue((contents / "Frameworks/libDictatorAudio.dylib").is_file())
        icon = contents / "Resources" / info["CFBundleIconFile"]
        self.assertEqual(icon.read_bytes(), (ASSETS / "AppIcon.icns").read_bytes())
