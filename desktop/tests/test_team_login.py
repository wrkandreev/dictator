import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from dictator_desktop.app import DictatorWindow
from dictator_desktop.team_client import TeamClient
from dictator_desktop.ui import application_icon, tray_icon
from PySide6.QtWidgets import QApplication, QSystemTrayIcon


class TestWindow(DictatorWindow):
    def prepare(self):
        pass


class FakeTray(QSystemTrayIcon):
    @staticmethod
    def isSystemTrayAvailable():
        return True

    def show(self):
        pass


class LoginWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch("dictator_desktop.app.QSystemTrayIcon", FakeTray))
        self.w = self.make_window()
        self.w.navigate(self.w.team_page)
        self.w.team_address.setText("https://team.example.org/")
        self.browser = self.enterContext(patch("dictator_desktop.team_client.QDesktopServices.openUrl", return_value=True))
        self.start = {"browser": str(uuid4()), "code": "001234", "expires_in": 300, "secret": "X" * 43}
        self.transport = self.enterContext(patch.object(self.w.team, "request"))

    def make_window(self):
        window = TestWindow(self.home)
        window.timer.stop()
        window.resize(840, 590)
        window.show()
        self.app.processEvents()
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.hide)
        return window

    def start_login(self):
        self.w.yandex_button.click()
        self.assertEqual(self.transport.call_args.args[1], "sessions/yandex")
        self.transport.call_args.args[2](self.start, 201, "")

    def test_browser_flow_reuses_session_and_sync(self):
        team = self.w.team
        self.assertTrue(self.w.method_yandex.isChecked())
        self.start_login()
        self.assertEqual(self.browser.call_args.args[0].toString(),
                         "https://team.example.org/auth/yandex/" + self.start["browser"] + "/")
        self.assertTrue(self.w.browser_panel.isVisible())
        self.assertEqual(self.w.pairing_code.text(), "001234")
        team.poll_browser()
        self.assertEqual(self.transport.call_args.kwargs["data"], {"secret": self.start["secret"]})
        self.transport.call_args.args[2]({"pending": True}, 200, "")
        self.assertTrue(team.browser_timer.isActive())
        team.browser_timer.stop()
        team.poll_browser()
        self.transport.call_args.args[2]({"token": "local-token", "expiry": "2030-10-10T00:00:00Z"}, 201, "")
        self.assertEqual(self.transport.call_args.args[1], "state")
        self.assertEqual(self.transport.call_args.kwargs["token"], "local-token")
        with patch.object(team.cache, "secret") as secret, patch.object(team, "update") as sync:
            self.transport.call_args.args[2]({
                "user_id": "99", "team_id": "team", "username": "existing", "access_revision": 0,
                "glossary": {"revision": 0}, "directory": {"revision": 0, "changed_contacts": 0},
            }, 200, "")
            sync.assert_called_once()
            self.assertEqual(secret.call_args.args[1], "local-token")
        self.assertTrue(self.w.sync_panel.isVisible())
        self.assertFalse(self.w.team_form.isVisible())
        self.assertIn("existing", self.w.team_user.text())
        self.assertFalse(team.browser_login)
        self.assertNotIn(self.start["secret"].encode(), (self.home / "team.sqlite3").read_bytes())
        self.w.team_logout.click()
        self.assertFalse(team.identity)
        self.assertTrue(self.w.team_form.isVisible())

    def test_cancel_and_server_without_yandex(self):
        self.start_login()
        self.w.browser_cancel.click()
        self.assertTrue(self.transport.call_args.kwargs["data"]["cancel"])
        self.assertFalse(self.w.team.browser_timer.isActive())
        self.assertFalse(self.w.team.busy)
        self.w.yandex_button.click()
        self.transport.call_args.kwargs["failed"]("Missing", 404, {})
        self.assertIn("пароль", self.w.team_error.text())
        self.w.method_local.click()
        self.assertTrue(self.w.team_local.isVisible())
        self.w.team_login.setText("legacy")
        self.w.team_password.setText("local-password")
        self.w.team_password.returnPressed.emit()
        self.assertEqual(self.transport.call_args.args[1], "sessions")
        self.assertEqual(self.w.team_password.text(), "")

    def test_denied_browser_launch_cancels_and_does_not_store_secret(self):
        self.browser.return_value = False
        self.start_login()
        self.assertTrue(self.transport.call_args.kwargs["data"]["cancel"])
        self.assertIsNone(self.w.team.browser_login)
        self.assertIn("браузер", self.w.team_health.text())
        self.assertFalse(self.w.team.busy)

    def test_bad_browser_response_allows_retry(self):
        team = TeamClient(self.home, self.w)
        with patch.object(team, "network") as network:
            reply = network.sendCustomRequest.return_value
            reply.attribute.return_value = 201
            reply.rawHeader.return_value = b""
            for payload in (b"[]", b'{"browser": 99}'):
                reply.readAll.return_value = payload
                team.start_browser("https://team.example.org", "Desktop")
                self.assertTrue(team.busy)
                reply.finished.connect.call_args.args[0]()
                self.assertIn("формату Dictator", team.error)
                self.assertIsNone(team.browser_login)
                self.assertFalse(team.browser_timer.isActive())
                self.assertFalse(team.busy)
            self.browser.assert_not_called()

    def test_macos_recording_available_without_a_physical_microphone(self):
        with patch("dictator_desktop.app.sys.platform", "darwin"):
            window = self.make_window()
            window.nav_settings.click()
            self.assertTrue(window.settings_page.isVisible())
            self.assertTrue(window.tray_choice.isVisible())
            self.assertTrue(window.voice_mode.isVisible())
            self.assertTrue(window.mic_choice.isVisible())
            self.assertEqual([a.text() for a in window.tray.contextMenu().actions()],
                             ["Открыть", "Начать запись", "Выход"])
            with patch.object(window, "refresh_devices") as refresh:
                window.finish("done", "prepare")
                refresh.assert_called_once()
            window.fill_devices({"microphones": [["off", "Без микрофона"]], "default_microphone": "off",
                                 "outputs": [["system", "Весь звук Mac"], ["off", "Без системного звука"]],
                                 "default_output": "system"}, "")
            window.navigate(window.upload_page)
            self.assertTrue(window.meeting_record.isVisible())
            self.assertTrue(window.meeting_record.isEnabled())
            self.assertIn("Только звук Mac", window.record_hint.text())
            window.output_choice.setCurrentIndex(1)
            self.assertFalse(window.meeting_record.isEnabled())
            self.assertFalse(window.tray_record.isEnabled())
            window.output_choice.setCurrentIndex(0)
            with patch.object(window, "start") as start:
                window.meeting_record.click()
                self.assertEqual(start.call_args.args[0], "meeting")

    def test_white_tray_and_saved_choice(self):
        w = self.w
        self.assertEqual(w.tray_choice.currentData(), "white")
        for size in (16, 18, 22, 32, 48):
            image = w.tray.icon().pixmap(size).toImage()
            colors = [image.pixelColor(x, y) for x in range(size) for y in range(size)]
            self.assertTrue(any(c.alpha() == 0 for c in colors))
            self.assertTrue(any(c.alpha() == 255 for c in colors))
            self.assertTrue(all(c.name() == "#ffffff" for c in colors if c.alpha()))
        w.tray_choice.setCurrentIndex(w.tray_choice.findData("dark"))
        self.assertEqual(w.tray.icon().pixmap(16).toImage(), tray_icon("dark").pixmap(16).toImage())
        self.assertEqual(w.windowIcon().pixmap(32).toImage(), application_icon().pixmap(32).toImage())
        w.settings.sync()
        self.assertEqual(self.make_window().tray_choice.currentData(), "dark")
