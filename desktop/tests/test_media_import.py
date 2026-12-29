import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QFileDialog, QLabel

from dictator_desktop.app import DictatorWindow
from dictator_desktop.runtime import MediaError, ProcessError, Task


class MediaImportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        with patch.object(QTimer, "singleShot"):
            self.window = DictatorWindow(self.root)
        self.addCleanup(self.window.deleteLater)
        self.window.timer.stop()
        self.window.ready = True

    def test_file_picker_and_drop_accept_audio_and_uncommon_containers(self):
        window = self.window
        self.assertIn("Аудио или видео", [label.text() for label in window.drop.findChildren(QLabel)])
        self.assertEqual(window.choose_button.accessibleName(), "Выбрать аудио или видео")
        for name in ("Сообщение.opus", "звонок.M4A", "лекция.mp4", "без расширения"):
            path = self.root / name
            path.touch()
            with self.subTest(name=name), patch.object(window, "start") as start:
                with patch.object(QFileDialog, "getOpenFileName", return_value=(str(path), "")) as picker:
                    window.choose_file()
                    filters = picker.call_args.args[3]
                    self.assertTrue(filters.startswith("Все файлы (*)"))
                    self.assertIn("*.mp3", filters)
                    self.assertIn("*.mp4", filters)
                window.drop.file_dropped.emit(str(path))
                self.assertEqual(start.call_count, 2)
                for call in start.call_args_list:
                    self.assertEqual((call.args[0], call.args[2]), ("media", name))
                    with patch.object(window.runtime, "transcribe") as transcribe:
                        call.args[1](None, None)
                        transcribe.assert_called_once_with(path, window.history, None, None)

    def test_media_errors_are_visible_without_opening_technical_details(self):
        for detail, expected in (("Stream map '0:a:0' matches no streams", "нет звуковой дорожки"),
                                 ("Invalid data found when processing input", "формат")):
            with self.subTest(detail=detail), patch.object(Task, "run", side_effect=ProcessError(detail)):
                with self.assertRaises(MediaError) as error:
                    self.window.runtime.normalize_audio(self.root / "file", self.root / "tmp.wav", Task())
                self.window.finish("media_error", "media", str(error.exception))
                self.assertIn(expected, self.window.upload_notice.text())
                self.assertTrue(self.window.choose_button.isEnabled())
