"""Regression tests for the handoff from recording to transcription."""

import sys
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QLineEdit, QMessageBox

from dictator_desktop.app import DictatorWindow
from dictator_desktop.history import History, flac_duration
from dictator_desktop.runtime import MeetingResult, Task
from dictator_desktop.speakers import make_document


def save_meeting(history, root):
    audio = root / "sample.flac"
    audio.write_bytes(b"audio")
    return history.save_meeting(uuid4().hex, datetime.now().astimezone(), audio)


class MeetingStorageTests(unittest.TestCase):
    def test_duration_from_existing_flac(self):
        with TemporaryDirectory() as directory:
            audio = Path(directory) / "meeting.flac"
            rate = 48000
            samples = rate * 3700
            audio.write_bytes(b"fLaC" + bytes(14) + ((rate << 44) | samples).to_bytes(8, "big"))
            self.assertEqual(flac_duration(audio), 3700)
            audio.write_bytes(b"fLaC")
            self.assertIsNone(flac_duration(audio))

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

    def test_team_glossaries_download_and_toggle_independently(self):
        w = self.window
        w.team.state = {"glossary_catalog": 3}
        catalog = {"revision": 3, "glossaries": [
            {"id": "it", "name": "IT-термины", "revision": 1, "term_count": 1},
            {"id": "a", "name": "Продукты", "revision": 2, "term_count": 1},
            {"id": "b", "name": "Клиенты", "revision": 3, "term_count": 1},
        ]}
        terms = {"it": "SSH", "a": "Продукт А", "b": "Клиент Б"}

        def request(method, route, callback, **kwargs):
            self.assertEqual(method, "GET")
            if route == "glossaries":
                callback(catalog)
                return
            _, identifier, revision = route.split("/")
            entry = next(item for item in catalog["glossaries"] if item["id"] == identifier)
            callback({"revision": int(revision), "snapshot": {"version": 1, "name": entry["name"],
                      "terms": [{"term": terms[identifier], "variants": []}]}})

        with patch.object(w.team, "request", side_effect=request) as transport:
            w.team.download_glossary_catalog(w.refresh_team_glossaries)
            self.assertEqual(transport.call_count, 4)
            w.team.download_glossary_catalog(w.refresh_team_glossaries)
            self.assertEqual(transport.call_count, 5)
        switches = {switch.text(): switch for switch in w.team_glossary_rows.widget().findChildren(QCheckBox)}

        def applied_terms():
            return {item["term"] for item in w.runtime.glossary_terms()}

        self.assertEqual(applied_terms(), {"SSH"})
        switches["Продукты"].click()
        switches["Клиенты"].click()
        self.assertEqual(applied_terms(), {"SSH", "Продукт А", "Клиент Б"})
        switches["Продукты"].click()
        w.default_glossary_enabled.click()
        self.assertEqual(applied_terms(), {"Клиент Б"})
        w.team.state = {}
        w.refresh_team_glossaries()
        self.assertEqual(applied_terms(), {"Клиент Б"})

    def test_saving_voice_from_recording_publishes_without_a_proposal(self):
        w = self.window
        record = self.open_processing_meeting()
        text = {"start": 0, "end": 10_000, "text": "Речь участника", "tokens": []}
        doc = make_document({"mic": True}, {"mic": [text]}, {}, "mic", None)
        w.history.publish_speakers(record, doc, None)
        w.task = None
        w.display_transcript(record)
        w.team.identity = {"server": "https://example.test", "user_id": "1", "team_id": "test"}
        w.team.token = "test"
        w.team.state = {"voices_mode": "approved"}
        vector = [1.0, *([0.0] * 191)]
        intervals = [["mic", 0, 10000]]

        def save_dialog(dialog):
            dialog.findChild(QLineEdit).setText("Мария")
            dialog.findChild(QDialogButtonBox).buttons()[0].click()
            return dialog.result()

        def run_worker(operation, work):
            w.finish_voice_job("done", operation, work(Task(), lambda *_: None))

        def request(method, endpoint, callback, **kwargs):
            if method == "GET":
                self.assertEqual(endpoint, "voices/publishing")
                callback({"enabled": True, "contacts": [
                    {"id": "contact", "name": "Мария", "company": "Маяк", "eligible": True},
                ]})
                return
            self.assertEqual(method, "PUT")
            self.assertEqual(kwargs["data"]["vector"], vector)
            self.assertEqual(kwargs["data"]["contact_id"], "contact")
            callback({"id": endpoint.rsplit("/", 1)[-1], "contact_id": "contact"})

        with (patch.object(QDialog, "exec", save_dialog), patch.object(w, "start", side_effect=run_worker),
              patch.object(w.runtime, "speaker_vectors", return_value=({"mic": vector}, {"mic": intervals})) as embed,
              patch.object(w.team, "request", side_effect=request) as transport, patch.object(w.team, "check")):
            w.remember_voice("mic", 0)
            self.assertEqual(embed.call_args.args[-1], {"mic": intervals})
            self.assertEqual(transport.call_count, 2)
        self.assertFalse(w.team.drafts())
        w.nav_voices.click()
        self.assertIs(w.pages.currentWidget(), w.voices_page)
        self.assertEqual(w.saved_voices.item(0, 0).text(), "Мария")
        self.assertEqual(w.saved_voices.item(0, 3).text(), "Опубликован")
        w.voice_source.click()
        self.assertEqual(w.selected, record.id)
        self.assertEqual(w.voice_filter.currentData(), "mic")

    def test_explicit_voice_contact_and_directory_assignment_use_contact_ids(self):
        w = self.window
        record = self.open_processing_meeting()
        text = {"start": 0, "end": 10_000, "text": "Речь участника", "tokens": []}
        doc = make_document({"mic": True}, {"mic": [text]}, {}, "mic", None)
        w.history.publish_speakers(record, doc, None)
        w.task = None
        w.display_transcript(record)
        w.team.identity = {"server": "https://example.test", "user_id": "1", "team_id": "test"}
        w.team.token = "test"
        w.team.state = {"voices_mode": "approved"}
        companies = [{"id": "a", "name": "Маяк"}, {"id": "b", "name": "Парус"}]
        contacts = [{"id": key, "name": "Анна", "company_id": key, "role": ""} for key in ("a", "b")]
        w.team.cache.put("directory", {"revision": 4, "companies": companies, "contacts": contacts,
                                      "profiles": []}, private=True)
        vector = [1.0, *([0.0] * 191)]
        intervals = [["mic", 0, 10000]]
        sent = []

        def request(method, endpoint, callback, **kwargs):
            if endpoint == "voices/publishing":
                callback({"enabled": True, "contacts": [dict(row, eligible=True) for row in contacts]})
                return
            self.assertEqual(method, "PUT")
            sent.append(kwargs["data"]["contact_id"])
            callback({"id": endpoint.rsplit("/", 1)[-1], "contact_id": sent[-1]})

        def select(dialog):
            combo = next(box for box in dialog.findChildren(QComboBox) if box.accessibleName() == "Контакт в справочнике")
            combo.setCurrentIndex(combo.findData("b"))
            dialog.findChild(QDialogButtonBox).buttons()[0].click()
            return dialog.result()

        def worker(operation, work):
            w.finish_voice_job("done", operation, work(Task(), lambda *_: None))

        with (patch.object(w.team, "request", side_effect=request), patch.object(w.team, "check"),
              patch.object(w.team, "refresh_directory"), patch.object(w, "start", side_effect=worker),
              patch.object(w.runtime, "speaker_vectors", return_value=({"mic": vector}, {"mic": intervals}))):
            with patch.object(QDialog, "exec", select):
                w.remember_voice("mic", 0)
            self.assertEqual(sent, ["b"])
            self.assertEqual(w.history.profiles()[0]["name"], "Анна")
            local = w.history.save_sample(record, w.voice_document["revision"], "mic", None, "Мой голос",
                                          vector, intervals)
            w.nav_directory.click()

            def choose_sample(dialog):
                combo = dialog.findChild(QComboBox)
                self.assertEqual(combo.count(), 2)
                combo.setCurrentIndex(combo.findData(local))
                dialog.findChild(QDialogButtonBox).buttons()[0].click()
                return dialog.result()

            with patch.object(QDialog, "exec", choose_sample):
                w.directory_voice.click()
            self.assertEqual(sent, ["b", "a"])
            self.assertFalse(w.history.queue_voice_sync(local, w.voice_sync.scope, "b"))
            self.assertEqual(w.history.voice_sync_states()[local]["status"], "published")

    def test_create_contact_and_company_in_one_form(self):
        w = self.window
        w.team.token = "fixture"
        w.team.cache.put("directory", {"revision": 0, "companies": [], "contacts": [], "profiles": []}, private=True)
        with patch.object(w.team, "refresh_directory") as refresh:
            w.nav_directory.click()
            self.assertIs(w.pages.currentWidget(), w.directory_page)

            def save(dialog):
                fields = dialog.findChildren(QLineEdit)
                fields[0].setText("Анна")
                fields[1].setText("Маяк")
                dialog.findChild(QDialogButtonBox).buttons()[0].click()
                return dialog.result()

            def request(method, endpoint, callback, **kwargs):
                self.assertEqual(method, "PUT")
                self.assertTrue(endpoint.startswith("directory/contacts/"))
                self.assertEqual(kwargs["data"], {"name": "Анна", "company_name": "Маяк", "role": ""})
                company = {"id": "company", "name": "Маяк"}
                contact = {"id": "contact", "company_id": "company", "name": "Анна", "role": ""}
                w.team.cache.put("directory", {"revision": 2, "companies": [company], "contacts": [contact],
                                               "profiles": []}, private=True)
                callback({"company": company, "contact": contact})

            with patch.object(QDialog, "exec", save), patch.object(w.team, "request", side_effect=request):
                w.directory_add_contact.click()
            self.assertEqual(refresh.call_count, 2)
            w.render_directory()
            self.assertEqual(w.directory_companies.item(0, 0).text(), "Маяк")
            self.assertEqual(w.directory_people.item(0, 0).text(), "Анна")

    def test_transcript_updates_without_replacing_note(self):
        w = self.window
        record = self.open_processing_meeting()
        w.note.setPlainText("Черновик")
        metadata = Qt.ItemDataRole.UserRole + 1
        self.assertEqual(w.list.item(0).data(metadata)[2], "Записано")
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
        self.assertEqual(w.list.item(0).data(metadata)[2], "Расшифровано")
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

    def start_capture(self):
        w = self.window
        stop = w.meeting_stop = Event()
        with patch("dictator_desktop.app.threading.Thread.start"):
            w.start("meeting", lambda *_: None)
        self.assertIs(w.upload_states.currentWidget(), w.capture_page)
        self.assertEqual(w.meeting_time.text(), "00:00:00")
        self.assertFalse(w.meeting_pause.isEnabled())
        return stop

    def test_stop_hides_recording_indicators_before_transcription(self):
        w = self.window
        stop = self.start_capture()
        w.events.put(("meeting_capture", {"recording": True, "levels": [20, 70]}))
        w.poll()
        self.assertIs(w.upload_states.currentWidget(), w.capture_page)
        self.assertEqual(w.mic_level.value(), 20)
        w.stop_meeting()
        self.assertTrue(stop.is_set())
        self.assertTrue(w.capture_page.isHidden())
        self.assertEqual(w.rail_activity.text(), "Завершение записи")

    def test_pause_resume_and_stop_while_paused(self):
        w = self.window
        stop = self.start_capture()
        w.show_capture({"recording": True})
        with patch.object(w.task, "set_paused", return_value=True) as send:
            for paused in (True, False, True):
                w.meeting_pause.click()
                send.assert_called_with(paused)
                self.assertFalse(w.meeting_pause.isEnabled())
                w.show_capture({"elapsed": 3700, "paused": paused, "levels": [0, 0]})
                self.assertEqual(w.meeting_time.text(), "01:01:40")
                self.assertEqual(w.meeting_pause.text(), "Продолжить" if paused else "Пауза")
                self.assertTrue(w.meeting_pause.isEnabled())
        w.meeting_end.click()
        self.assertTrue(stop.is_set())

    def test_settings_remember_source_and_prevent_unintended_fallback(self):
        w = self.window
        w.task = None
        w.operation = ""
        devices = {
            "microphones": [["m", "Микрофон"]],
            "outputs": [["a", "Динамики"], ["b", "Наушники"]],
            "default_microphone": "m", "default_output": "a",
        }
        w.fill_devices(devices, "")
        self.assertTrue(w.meeting_record.isEnabled())
        self.assertTrue(w.upload_page.isAncestorOf(w.meeting_record))
        self.assertTrue(w.settings_page.isAncestorOf(w.mic_choice))
        w.output_choice.setCurrentIndex(1)
        w.fill_devices(devices, "")
        self.assertEqual(w.output_choice.currentData(), "b")
        w.fill_devices(dict(devices, outputs=devices["outputs"][:1]), "")
        self.assertFalse(w.meeting_record.isEnabled())
        self.assertIsNone(w.output_choice.currentData())

    def test_device_failure_does_not_block_video_or_recovery(self):
        w = self.window
        with patch.object(w, "refresh_devices") as refresh:
            w.finish("done", "prepare")
            refresh.assert_called_once()
        with patch.object(w.runtime, "has_pending_meeting", return_value=True):
            w.fill_devices(None, "No audio service")
            self.assertTrue(w.choose_button.isEnabled())
            self.assertFalse(w.meeting_recover.isHidden())
            self.assertTrue(w.meeting_record.isHidden())

    def test_exit_when_worker_finishes_in_confirmation_dialog(self):
        w = self.window
        w.operation = "media"

        def finish_video(*args):
            w.finish("done", "media")
            return QMessageBox.StandardButton.Yes

        event = QCloseEvent()
        with patch.object(QMessageBox, "question", side_effect=finish_video):
            w.closeEvent(event)
        self.assertTrue(event.isAccepted())
