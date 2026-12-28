"""Regression tests for the handoff from recording to transcription."""

import sys
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from PySide6.QtCore import QTimer
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication, QMessageBox

from dictator_desktop.app import DictatorWindow
from dictator_desktop.history import History
from dictator_desktop.runtime import MeetingResult, Task


def save_meeting(history, root):
    audio = root / "sample.flac"
    audio.write_bytes(b"audio")
    return history.save_meeting(uuid4().hex, datetime.now().astimezone(), audio)


class MeetingStorageTests(unittest.TestCase):
    def test_late_transcript_cannot_recreate_deleted_meeting(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            history = History(root)
            record = save_meeting(history, root)
            draft = root / "draft.txt"
            draft.write_text("Текст встречи", encoding="utf-8-sig")
            history.delete(record.id)
            with self.assertRaises(ValueError):
                history.save_transcript(record, draft)
            self.assertEqual(history.list(), [])
            self.assertEqual(list(history.transcripts.iterdir()), [])


@unittest.skipUnless(sys.platform in {"win32", "linux"}, "Meeting capture is unavailable")
class MeetingWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        with patch.object(QTimer, "singleShot"):
            self.window = DictatorWindow(self.root)
        self.addCleanup(self.window.deleteLater)
        self.window.timer.stop()
        self.window.ready = True
        self.window.task = Task()
        self.window.operation = "meeting"

    def open_processing_meeting(self):
        w = self.window
        record = save_meeting(w.history, self.root)
        w.events.put(("meeting_audio", record))
        w.poll()
        w.open_record(record.id)
        return record

    def test_transcript_updates_without_replacing_note(self):
        w = self.window
        record = self.open_processing_meeting()
        w.note.setPlainText("Черновик")
        self.assertFalse(w.delete_button.isEnabled())
        self.assertFalse(w.copy_text_button.isEnabled())
        with patch.object(QMessageBox, "exec", side_effect=AssertionError("Unexpected deletion dialog")):
            w.delete_history_item(w.list.item(0))
        draft = self.root / "draft.txt"
        draft.write_text("Текст встречи", encoding="utf-8-sig")
        w.history.save_transcript(record, draft)
        w.events.put(("done", "meeting", MeetingResult(record)))
        w.poll()
        self.assertEqual(w.transcript.toPlainText(), "Текст встречи")
        self.assertTrue(w.copy_text_button.isEnabled())
        self.assertTrue(w.delete_button.isEnabled())
        self.assertEqual(w.note.toPlainText(), "Черновик")
        self.assertTrue(w.save_button.isEnabled())
        w.navigate(w.history_page)
        self.assertEqual(History(self.root).list()[0].note, "Черновик")

    def test_cancellation_keeps_audio_and_allows_retry(self):
        w = self.window
        record = self.open_processing_meeting()
        w.events.put(("cancelled", "meeting"))
        w.poll()
        self.assertTrue((w.history.audio / record.audio_name).is_file())
        self.assertTrue(w.delete_button.isEnabled())
        self.assertFalse(w.retry_meeting.isHidden())
        self.assertTrue(w.retry_meeting.isEnabled())
        self.assertFalse(w.copy_button.isEnabled())

    def test_stop_hides_recording_indicators_before_transcription(self):
        w = self.window
        stop = w.meeting_stop = Event()
        w.update_meeting_controls()
        w.events.put(("meeting_capture", {"recording": True, "levels": [20, 70]}))
        w.poll()
        self.assertFalse(w.mic_level.isHidden())
        w.stop_meeting()
        self.assertTrue(stop.is_set())
        for widget in (w.meeting_time, w.mic_level, w.output_level, w.meeting_end):
            self.assertTrue(widget.isHidden())
        self.assertEqual(w.rail_activity.text(), "Завершение записи")

    def test_devices_load_if_meeting_page_was_opened_during_video_processing(self):
        w = self.window
        w.operation = "video"
        with patch.object(w, "refresh_devices") as refresh:
            w.open_meeting()
            refresh.assert_not_called()
            w.finish("cancelled", "video")
            refresh.assert_called_once()

    def test_recovery_does_not_require_connected_devices(self):
        w = self.window
        w.task = None
        w.operation = ""
        with (
            patch.object(w.runtime, "has_pending_meeting", return_value=True),
            patch.object(w, "refresh_devices") as refresh,
        ):
            w.update_meeting_controls()
            w.open_meeting()
            refresh.assert_not_called()
            self.assertFalse(w.meeting_recover.isHidden())

    def test_exit_when_worker_finishes_in_confirmation_dialog(self):
        w = self.window
        w.operation = "video"

        def finish_video(*args):
            w.finish("done", "video")
            return QMessageBox.StandardButton.Yes

        event = QCloseEvent()
        with patch.object(QMessageBox, "question", side_effect=finish_video):
            w.closeEvent(event)
        self.assertTrue(event.isAccepted())
