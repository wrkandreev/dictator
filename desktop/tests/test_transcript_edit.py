import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PySide6.QtCore import QTimer
from PySide6.QtGui import QTextDocument
from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QLineEdit

from dictator_desktop.app import DictatorWindow
from dictator_desktop.glossary import GlossaryMatcher
from dictator_desktop.history import History
from dictator_desktop.speakers import export, make_document


class TranscriptEditTests(unittest.TestCase):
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

    def open_transcript(self, payload, document=None):
        draft = self.root / "draft.txt"
        draft.write_bytes(payload)
        self.record = self.window.history.save(self.root / "video.mp4", draft, document)
        self.window.load_history()
        self.window.open_record(self.record.id)
        return self.window.history.transcripts / self.record.transcript_name

    def correct_last(self, phrase, corrected):
        window = self.window
        document = window.transcript.document()
        cursor = document.find(phrase, document.characterCount() - 1, QTextDocument.FindFlag.FindBackward)
        self.assertTrue(cursor.hasSelection())
        window.transcript.setTextCursor(cursor)
        self.assertTrue(window.correct_text_button.isEnabled())

        def accept(dialog):
            dialog.findChild(QLineEdit).setText(corrected)
            dialog.findChild(QDialogButtonBox).buttons()[0].click()
            return dialog.result()

        with patch.object(QDialog, "exec", accept):
            window.correct_text_button.click()

    def test_plain_preserves_occurrences_whitespace_and_line_endings(self):
        source = "тен зум\r\n\n[00:00:04 – 00:00:12] 😀  тен зум и тен зум.\r\n"
        path = self.open_transcript(source.encode("utf-8-sig"))
        self.window.note.setPlainText("Черновик")
        self.correct_last("тен зум", "Тензум")
        expected = source.replace("и тен зум.", "и Тензум.")
        self.assertEqual(path.read_bytes(), expected.encode("utf-8-sig"))
        self.assertEqual(self.window.transcript_text, expected.replace("\r\n", "\n"))
        self.assertEqual(self.window.note.toPlainText(), "Черновик")
        self.assertTrue(self.window.personal_glossary_open.isEnabled())
        self.assertEqual(GlossaryMatcher(self.window.runtime.glossary_terms()).apply("тен зум"), "Тензум")

    def test_filtered_edit_keeps_speakers_and_saved_sample(self):
        def segment(start):
            return {"start": start, "end": start + 10_000, "text": "Привет, тен зум.", "tokens": []}

        document = make_document({"mic": True, "output": True},
                                 {"mic": [segment(0), segment(22000)], "output": [segment(11000)]}, {}, "mic", None)
        document["names"]["output"] = "Мария"
        path = self.open_transcript(export(document), document)
        window = self.window
        window.history.save_sample(self.record, window.voice_document["revision"], "output", None,
                                   "Мария", [1.0] + [0.0] * 191, [["output", 11000, 21000]])
        window.voice_filter.setCurrentIndex(window.voice_filter.findData("output"))
        self.correct_last("тен зум", "Тензум")
        self.correct_last("Привет", "Здравствуйте")
        reopened = History(self.root)
        stored = reopened.speaker_document(self.record.id)
        document["rows"][1]["text"] = "Здравствуйте, Тензум."
        self.assertEqual(stored["rows"], document["rows"])
        self.assertEqual(path.read_bytes(), export(document))
        self.assertEqual(window.voice_filter.currentData(), "output")
        self.assertTrue(reopened.has_samples(self.record.id))

    def test_skip_timecodes_external_changes_and_report_dictionary_failure(self):
        path = self.open_transcript(b"[00:00:02 - 00:00:09] foo")
        self.correct_last("00:00:09", "foo")
        self.assertEqual(self.window.personal_glossary.entries(), [])
        path.write_bytes(b"external")
        self.correct_last("foo", "bar")
        self.assertEqual(path.read_bytes(), b"external")
        self.assertEqual(self.window.personal_glossary.entries(), [])
        self.window.display_transcript(self.record)
        with patch.object(self.window.personal_glossary, "remember", side_effect=OSError("disk error")):
            self.correct_last("external", "corrected")
        self.assertEqual(path.read_bytes(), b"corrected")
        self.assertIn("disk error", self.window.detail_notice.text())
