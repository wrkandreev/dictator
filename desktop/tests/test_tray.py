import sys
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QMessageBox, QSystemTrayIcon

from dictator_desktop.app import DictatorWindow
from dictator_desktop.ui import application_icon, tray_icon


class TrayWindow(DictatorWindow):
    def prepare(self):
        pass


class FakeTray(QSystemTrayIcon):
    available = True

    @staticmethod
    def isSystemTrayAvailable():
        return FakeTray.available

    def show(self):
        pass


@unittest.skipUnless(sys.platform in {"linux", "win32", "darwin"}, "Tray recording is unavailable")
class TrayTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        FakeTray.available = True
        self.enterContext(patch("dictator_desktop.app.QSystemTrayIcon", FakeTray))
        temp = self.enterContext(TemporaryDirectory())
        self.window = TrayWindow(Path(temp))
        self.window.timer.stop()
        self.window.show()
        self.app.processEvents()
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.hide)
        self.window.ready = True
        self.window.mic_choice.addItem("Тестовый микрофон", "mic")
        self.window.output_choice.addItem("Тестовый выход", "output")
        self.window.mic_choice.setCurrentIndex(self.window.mic_choice.findData("mic"))
        self.window.output_choice.setCurrentIndex(self.window.output_choice.findData("output"))
        self.window.update_meeting_controls()

    def test_minimize_and_open_from_tray(self):
        for size in (16, 32, 48):
            expected = application_icon().pixmap(size).toImage()
            self.assertEqual(self.window.windowIcon().pixmap(size).toImage(), expected)
            self.assertEqual(self.window.tray.icon().pixmap(size).toImage(), tray_icon().pixmap(size).toImage())
        menu = self.window.tray.contextMenu()
        self.assertEqual([action.text() for action in menu.actions()], ["Открыть", "Начать запись", "Выход"])
        self.window.showMinimized()
        self.app.processEvents()
        if sys.platform != "win32":
            self.assertTrue(self.window.isMinimized())
            self.assertFalse(self.window.isHidden())
        else:
            self.assertTrue(self.window.isHidden())
        menu.actions()[0].trigger()
        self.assertTrue(self.window.isVisible())
        self.assertFalse(self.window.isMinimized())

    @unittest.skipUnless(sys.platform == "linux", "Linux keeps the minimized window in the dock")
    def test_linux_can_restore_from_dock_and_keep_tray(self):
        tray = self.window.tray
        self.window.showMinimized()
        self.app.processEvents()
        self.assertFalse(self.window.isHidden())
        self.window.showNormal()
        self.app.processEvents()
        self.assertTrue(self.window.isVisible())
        self.assertFalse(self.window.isMinimized())
        self.assertIs(self.window.tray, tray)
        self.assertTrue(self.window.tray_record.isEnabled())

    def test_minimize_remains_visible_to_window_manager_without_tray(self):
        FakeTray.available = False
        self.window.showMinimized()
        self.app.processEvents()
        self.assertTrue(self.window.isMinimized())
        self.assertFalse(self.window.isHidden())

    def test_record_action_uses_existing_capture_controls(self):
        with patch.object(self.window, "start_meeting") as start:
            self.window.tray_record.trigger()
            start.assert_called_once_with()
        self.window.operation = "meeting"
        self.window.task = object()
        self.window.meeting_stop = threading.Event()
        self.window.update_meeting_controls()
        self.assertEqual(self.window.tray_record.text(), "Остановить запись")
        self.window.tray_record.trigger()
        self.assertIsNone(self.window.meeting_stop)
        self.assertEqual(self.window.tray_record.text(), "Начать запись")
        self.assertFalse(self.window.tray_record.isEnabled())

    def test_quit_waits_for_recording_to_be_saved(self):
        self.window.operation = "meeting"
        self.window.task = object()
        self.window.meeting_stop = threading.Event()
        with patch("dictator_desktop.app.QMessageBox", wraps=QMessageBox) as messages:
            messages.StandardButton = QMessageBox.StandardButton
            messages.question.return_value = QMessageBox.StandardButton.Yes
            self.window.tray.contextMenu().actions()[2].trigger()
        self.assertTrue(self.window.exit_after_meeting)
        self.assertIsNone(self.window.meeting_stop)
        self.assertTrue(self.window.isVisible())
        with patch("dictator_desktop.app.QApplication", wraps=QApplication) as application:
            self.window.finish("done", "meeting")
            application.quit.assert_called_once_with()
        self.assertFalse(self.window.isVisible())
