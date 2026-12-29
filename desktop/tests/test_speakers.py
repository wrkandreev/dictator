import hashlib
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from dictator_desktop.history import History
from dictator_desktop.recognizer import timed_segment
from dictator_desktop.speakers import clean_intervals, echo_candidates, export, make_document, suggest
from dictator_desktop.voice_excerpts import preferred_excerpts, split_excerpts


def segment(text="Айдентику обсудим после встречи."):
    parts = text.split()
    return dict(start=3000, end=6500, text=text,
                tokens=[[(" " if i else "") + word, 3000 + 500 * i, 3500 + 500 * i, -.1]
                        for i, word in enumerate(parts)])


class SpeakerTests(unittest.TestCase):
    def test_token_timestamps_are_relative_to_the_segment_and_block(self):
        raw = SimpleNamespace(start=2., end=3., text=" Да.", tokens=[" Да."],
                              timestamps=[.12], end_timestamps=[.31], logprobs=[-.1])
        self.assertEqual(timed_segment(300., raw)["tokens"], [[" Да.", 302120, 302310, -.1]])

    def test_attribution_and_overlap(self):
        text = segment()
        doc = make_document({"mixed": True}, {"mixed": [text]}, {
            "mixed": [[3000, 4000, 0], [4000, 4500, 0], [4000, 5000, 1]],
        }, "mic", None)
        self.assertEqual([row["speaker"] for row in doc["rows"]], ["mixed-0", "unknown", "mixed-1"])
        self.assertEqual(" ".join(row["text"] for row in doc["rows"]), text["text"])

    def test_preserve_sources_and_short_answers(self):
        doc = make_document({"mic": True, "output": True},
                            {"mic": [segment("Да.")], "output": [segment("Да.")]}, {}, "mic", None)
        self.assertEqual(doc["labels"]["mic"], "Микрофон")
        self.assertEqual(len(doc["rows"]), 2)
        self.assertEqual(echo_candidates(doc["rows"]), [])
        row = segment()
        doc = make_document({"mic": True, "output": True}, {"mic": [row], "output": [row]}, {}, "mic", None)
        self.assertEqual(len(echo_candidates(doc["rows"])), 1)

    def test_match_requires_margin_and_respects_rejection(self):
        alice = dict(id="a", name="Анна", vectors=[[1., 0.]])
        bob = dict(id="b", name="Борис", vectors=[[.999, .01]])
        self.assertEqual(suggest([1., 0.], [alice], [])["id"], "a")
        self.assertIsNone(suggest([1., 0.], [alice, bob], []))
        self.assertIsNone(suggest([1., 0.], [alice], ["a"]))
        self.assertIsNone(suggest([0., 1.], [alice], []))

    def test_solo_speech_is_track_specific_and_trims_overlaps(self):
        doc = {"rows": [
            dict(source="mic", speaker="mic", start=0, end=20000),
            dict(source="output", speaker="output-1", start=0, end=18000),
            dict(source="output", speaker="unknown", start=1000, end=3000),
            dict(source="output", speaker="output-2", start=16000, end=20000),
        ], "turns": {"output": [[0, 18000, 1], [8000, 9000, 2]]}}
        self.assertEqual(clean_intervals(doc, "output-1"),
                         [["output", 0, 1000], ["output", 3000, 8000], ["output", 9000, 16000]])
        self.assertEqual(clean_intervals(doc, "mic"), [["mic", 0, 20000]])
        self.assertFalse(clean_intervals(doc, "unknown"))
        doc["rows"][1]["echo"] = True
        self.assertFalse(clean_intervals(doc, "output-1"))

    def test_additional_headset_sample_contributes_to_matching(self):
        profile = dict(id="team/a", name="Анна", vectors=[[1., 0.]])
        headset = [.6, .8]
        self.assertIsNone(suggest(headset, [profile], []))
        profile["vectors"].append(headset)
        for voice in profile["vectors"]:
            self.assertEqual(suggest(voice, [profile], [])["id"], "team/a")

    def test_short_answers_add_up_across_the_recording(self):
        rows = [dict(source="mixed", speaker="mixed-0", start=n * 1000, end=n * 1000 + 250)
                for n in range(32)]
        doc = {"rows": rows, "turns": {"mixed": [[row["start"], row["end"], 0] for row in rows]}}
        excerpts = clean_intervals(doc, "mixed-0")
        self.assertEqual(len(excerpts), 32)
        self.assertEqual(sum(b - a for _, a, b in excerpts), 8000)

    def test_long_utterance_keeps_the_tail_selectable(self):
        pieces = split_excerpts([["mic", 500, 60_501], ["output", 61_000, 63_000]])
        self.assertEqual(pieces[0][1], 500)
        self.assertEqual(pieces[-2][2], 60_501)
        self.assertEqual(sum(b - a for _, a, b in pieces), 62_001)
        self.assertTrue(all(0 < b - a <= 30_000 for _, a, b in pieces))
        chosen = preferred_excerpts(pieces)
        self.assertEqual(chosen, {2, 3})

    def test_merged_participant_uses_both_tracks_without_double_counting(self):
        doc = {"rows": [
            dict(source="mic", speaker="manual", start=0, end=300),
            dict(source="output", speaker="manual", start=200, end=4000),
            dict(source="mic", speaker="manual", start=5000, end=9000),
            dict(source="output", speaker="manual", start=10000, end=12000, echo=True),
            dict(source="mic", speaker="other", start=12000, end=24000),
            dict(source="output", speaker="manual", start=30000, end=60000),
        ], "turns": {}, "names": {"manual": "Анна", "other": "Анна"}}
        self.assertEqual(clean_intervals(doc, "manual"), [
            ["mic", 0, 300], ["output", 300, 4000], ["mic", 5000, 9000], ["output", 30000, 52000],
        ])
        self.assertEqual(clean_intervals(doc, "manual", limit_ms=None)[-1][-1], 60000)


class SpeakerHistoryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.history = History(self.root)
        audio = self.root / "audio.flac"
        audio.write_bytes(b"mixed")
        mic = self.root / "mic.flac"
        mic.write_bytes(b"mic")
        self.record = self.history.save_meeting(uuid4().hex, datetime.now(), audio, {"mic": mic})
        self.path = self.history.transcripts / self.record.transcript_name
        doc = make_document({"mic": True}, {"mic": [segment()]}, {}, "mic", None)
        self.doc = self.history.publish_speakers(self.record, doc, None)

    def test_edits_keep_path_note_and_external_version(self):
        self.history.save_note(self.record.id, "Заметка")
        changed = dict(self.doc, names={"mic": "Анна"})
        published = self.history.publish_speakers(self.record, changed, self.doc["revision"])
        self.assertIn("Анна", self.path.read_text(encoding="utf-8-sig"))
        self.assertEqual(self.history.list()[0].note, "Заметка")
        self.path.write_text("Ручная правка", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.history.publish_speakers(self.record, self.doc, published["revision"])
        self.history.publish_speakers(self.record, self.doc, published["revision"], overwrite=True)
        backup, = self.history.transcripts.glob("*.copy-*.txt")
        self.assertEqual(backup.read_text(encoding="utf-8"), "Ручная правка")

    def test_distinct_excerpts_are_kept_and_duplicates_cannot_rename(self):
        args = self.record, self.doc["revision"], "mic"
        first = self.history.save_sample(*args, None, "Анна", [1., 0.], [["mic", 0, 8000]])
        profile, = self.history.profiles()
        second = self.history.save_sample(*args, profile["id"], "Анна", [0., 1.], [["mic", 9000, 18000]])
        with self.assertRaisesRegex(ValueError, "уже сохранены"):
            self.history.save_sample(*args, profile["id"], "Анна", [1., 0.], [["mic", 0, 8000]],
                                     confirm_as="Елена")
        self.assertEqual(self.history.speaker_document(self.record.id), self.doc)
        self.assertEqual(self.path.read_bytes(), export(self.doc))
        self.assertEqual([key for key, _ in self.history.profiles()[0]["samples"]], [second, first])

    def test_failed_confirmation_does_not_queue_a_sample_or_change_transcript(self):
        with patch.object(Path, "replace", side_effect=OSError("read only")), self.assertRaises(OSError):
            self.history.save_sample(self.record, self.doc["revision"], "mic", None, "Анна", [1., 0.],
                                     [["mic", 0, 8000]], sync_scope="team", contact="a", confirm_as="Анна")
        self.assertEqual(self.history.speaker_document(self.record.id), self.doc)
        self.assertEqual(self.path.read_bytes(), export(self.doc))
        self.assertFalse(self.history.profiles())
        self.assertFalse(self.history.voice_sync_states())

    def test_recover_after_rename_before_database_commit(self):
        changed = dict(self.doc, names={"mic": "Анна"}, revision="pending")
        payload = export(changed)
        with closing(sqlite3.connect(self.history.database)) as db, db:
            db.execute("INSERT INTO speaker_publications VALUES (?, ?, ?)", (
                self.record.id, json.dumps([json.dumps(changed), False]), hashlib.sha256(payload).hexdigest(),
            ))
        self.path.write_bytes(payload)
        reopened = History(self.root)
        self.assertEqual(reopened.speaker_document(self.record.id)["revision"], "pending")
        self.assertEqual(self.path.read_bytes(), payload)

    def test_delete_tracks_samples_and_prevent_late_publication(self):
        self.history.save_sample(self.record, self.doc["revision"], "mic", None, "Анна",
                                 [1.0] + [0.0] * 191, [["mic", 0, 8000]])
        self.assertEqual(len(self.history.profiles()), 1)
        self.history.delete(self.record.id)
        self.assertFalse(self.history.track_path(self.record, "mic").exists())
        self.assertEqual(self.history.profiles(), [])
        with self.assertRaises(ValueError):
            self.history.publish_speakers(self.record, self.doc, self.doc["revision"])
        self.assertFalse(self.path.exists())


if __name__ == "__main__":
    unittest.main()
