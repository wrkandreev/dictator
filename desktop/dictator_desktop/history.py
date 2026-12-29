from __future__ import annotations

import codecs
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from threading import Event
from uuid import uuid4

from dictator_desktop.speakers import EMBEDDING_VERSION, clean_name, digest, export


@dataclass(frozen=True)
class Recording:
    id: str
    source_name: str
    created_at: str
    transcript_name: str
    note: str
    audio_name: str = ""


def flac_duration(path: Path) -> float | None:
    """Read the fixed STREAMINFO fields, including for meetings saved before v0.3."""
    try:
        with path.open("rb") as audio:
            header = audio.read(26)
    except OSError:
        return None
    if len(header) != 26 or header[:4] != b"fLaC" or header[4] & 0x7F:
        return None
    # 20 bits sample rate, 8 bits channel count and depth, 36 bits total samples.
    fields = int.from_bytes(header[18:26], "big")
    rate = fields >> 44
    samples = fields & ((1 << 36) - 1)
    return samples / rate if rate and samples else None


def search_text(text: str) -> str:
    return text.casefold().replace("ё", "е")


def search_terms(query: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(re.findall(r"\w+", search_text(query))))


class History:
    def __init__(self, data_dir: Path):
        self.transcripts = data_dir / "Transcripts"
        self.transcripts.mkdir(parents=True, exist_ok=True)
        self.audio = data_dir / "Audio"
        self.pending_deletes = data_dir / ".pending-delete"
        self.database = data_dir / "history.sqlite3"
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                CREATE TABLE IF NOT EXISTS recordings (
                    id TEXT PRIMARY KEY,
                    source_name TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    transcript_name TEXT NOT NULL UNIQUE,
                    note TEXT NOT NULL DEFAULT '',
                    audio_name TEXT NOT NULL DEFAULT ''
                )
            """)
            columns = {column[1] for column in db.execute("PRAGMA table_info(recordings)")}
            if "audio_name" not in columns:
                db.execute("ALTER TABLE recordings ADD COLUMN audio_name TEXT NOT NULL DEFAULT ''")
            db.execute("""
                CREATE TABLE IF NOT EXISTS speaker_transcripts (
                    recording_id TEXT PRIMARY KEY, document TEXT NOT NULL, checksum TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS speaker_publications (
                    recording_id TEXT PRIMARY KEY, document TEXT NOT NULL, checksum TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS voice_profiles (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS voice_samples (
                    id TEXT PRIMARY KEY, profile_id TEXT NOT NULL, recording_id TEXT NOT NULL,
                    speaker TEXT NOT NULL, version TEXT NOT NULL, vector TEXT NOT NULL, intervals TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS voice_sync (
                    sample TEXT PRIMARY KEY, scope TEXT NOT NULL DEFAULT '', contact TEXT,
                    status TEXT NOT NULL DEFAULT 'queued'
                )
            """)
            self._recover_deletes(db)
            self._recover_publications(db)
        for temporary in self.transcripts.glob(".speakers-*"):
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass

    def list(self) -> list[Recording]:
        with closing(sqlite3.connect(self.database)) as db:
            rows = db.execute("""
                SELECT id, source_name, created_at, transcript_name, note, audio_name
                FROM recordings ORDER BY created_at DESC, rowid DESC
            """)
            return [Recording(*row) for row in rows]

    def save(self, source: Path, draft: Path, document: dict | None = None) -> Recording:
        now = datetime.now().astimezone()
        identifier = uuid4().hex
        filename = f"{now:%Y-%m-%d_%H-%M-%S}_{source.stem[:64]}_{identifier[:8]}.txt"
        recording = Recording(identifier, source.name, now.isoformat(), filename, "")
        self._write_transcript(recording, draft)
        try:
            with closing(sqlite3.connect(self.database)) as db, db:
                db.execute("""
                    INSERT INTO recordings (id, source_name, created_at, transcript_name, note)
                    VALUES (?, ?, ?, ?, '')
                """, (identifier, source.name, recording.created_at, filename))
                if document is not None:
                    db.execute("INSERT INTO speaker_transcripts VALUES (?, ?, ?)", (
                        identifier, json.dumps(dict(document, revision=uuid4().hex), ensure_ascii=False), digest(draft),
                    ))
        except (OSError, sqlite3.Error):
            (self.transcripts / filename).unlink(missing_ok=True)
            raise
        return recording

    def save_meeting(
        self, identifier: str, started_at: datetime, audio: Path, tracks: dict[str, Path] | None = None,
    ) -> Recording:
        stem = f"meeting_{started_at:%Y-%m-%d_%H-%M-%S}_{identifier}"
        record = Recording(
            identifier, f"Встреча {started_at:%d.%m.%Y %H:%M}",
            started_at.isoformat(), f"{stem}.txt", "", f"{stem}.flac",
        )
        self.audio.mkdir(exist_ok=True)
        destination = self.audio / record.audio_name
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("""
                SELECT id, source_name, created_at, transcript_name, note, audio_name
                FROM recordings WHERE id = ?
            """, (identifier,)).fetchone()
            if prior:
                return Recording(*prior)
            moved = []
            try:
                for source, target in [(audio, destination), *(
                    (path, self.track_path(record, role)) for role, path in (tracks or {}).items()
                )]:
                    if not target.is_file():
                        source.replace(target)
                        moved.append((source, target))
                db.execute("""
                    INSERT INTO recordings (id, source_name, created_at, transcript_name, audio_name)
                    VALUES (?, ?, ?, ?, ?)
                """, (record.id, record.source_name, record.created_at, record.transcript_name, record.audio_name))
                db.commit()
            except (OSError, sqlite3.Error):
                for source, target in reversed(moved):
                    target.replace(source)
                raise
        return record

    def track_path(self, record: Recording, role: str) -> Path:
        if role not in {"mic", "output"} or not record.audio_name:
            raise ValueError("Неизвестный источник встречи.")
        return self.audio / f"{Path(record.audio_name).stem}.{role}.flac"

    def meeting_sources(self, record: Recording) -> dict[str, Path]:
        if not record.audio_name:
            return {}
        tracks = {role: self.track_path(record, role) for role in ("mic", "output")}
        return ({role: path for role, path in tracks.items() if path.is_file()}
                or {"mixed": self.audio / record.audio_name})

    def speaker_document(self, identifier: str) -> dict | None:
        with closing(sqlite3.connect(self.database)) as db:
            row = db.execute(
                "SELECT document FROM speaker_transcripts WHERE recording_id = ?", (identifier,),
            ).fetchone()
        return json.loads(row[0]) if row else None

    def speaker_record_ids(self) -> list[str]:
        with closing(sqlite3.connect(self.database)) as db:
            return [row[0] for row in db.execute("""
                SELECT r.id FROM recordings r JOIN speaker_transcripts t ON t.recording_id = r.id
                ORDER BY r.created_at DESC, r.rowid DESC
            """)]

    def publish_speakers(self, record: Recording, document: dict, expected: str | None,
                         *, overwrite=False, invalidate_samples=False,
                         add_sample: Callable[[sqlite3.Connection], None] | None = None) -> dict:
        path = self.transcripts / record.transcript_name
        payload = export(document)
        if not document["rows"]:
            raise ValueError("Речь не обнаружена.")
        checksum = hashlib.sha256(payload).hexdigest()
        document = dict(document, revision=uuid4().hex)
        serialized = json.dumps(document, ensure_ascii=False)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self._recover_publications(db)
            self._require_record(db, record)
            prior = db.execute(
                "SELECT document, checksum FROM speaker_transcripts WHERE recording_id = ?", (record.id,),
            ).fetchone()
            if (json.loads(prior[0])["revision"] if prior else None) != expected:
                raise ValueError("Стенограмма уже изменилась. Откройте её снова.")
            previous_checksum = digest(path) if path.is_file() else None
            if prior and previous_checksum != prior[1] and not overwrite:
                raise ValueError("TXT изменён вне приложения. Сохраните копию или подтвердите замену.")
            if overwrite and previous_checksum:
                backup = path.with_name(f"{path.stem}.copy-{uuid4().hex[:8]}.txt")
                shutil.copyfile(path, backup)
            # A journal entry survives a crash between the filesystem and SQLite commits.
            db.execute("INSERT INTO speaker_publications VALUES (?, ?, ?)", (
                record.id, json.dumps([serialized, invalidate_samples]), checksum,
            ))
            db.commit()
            db.execute("BEGIN IMMEDIATE")
            self._require_record(db, record)
            active = db.execute("SELECT document FROM speaker_publications WHERE recording_id = ?",
                                (record.id,)).fetchone()
            if not active or json.loads(active[0])[0] != serialized:
                raise ValueError("Операция замены уже завершилась. Откройте запись снова.")
            db.execute("SAVEPOINT publish")
            try:
                if (digest(path) if path.is_file() else None) != previous_checksum:
                    raise ValueError("TXT изменился во время сохранения.")
                with tempfile.NamedTemporaryFile(dir=self.transcripts, prefix=".speakers-", delete=False) as stream:
                    temporary = Path(stream.name)
                    try:
                        stream.write(payload)
                        stream.flush()
                        os.fsync(stream.fileno())
                    except OSError:
                        stream.close()
                        temporary.unlink(missing_ok=True)
                        raise
                try:
                    if add_sample:
                        add_sample(db)
                    temporary.replace(path)
                finally:
                    temporary.unlink(missing_ok=True)
            except (OSError, ValueError, sqlite3.Error):
                db.execute("ROLLBACK TO publish")
                db.execute("DELETE FROM speaker_publications WHERE recording_id = ?", (record.id,))
                db.commit()
                raise
            self._recover_publications(db)
        return document

    def _recover_publications(self, db: sqlite3.Connection) -> None:
        rows = db.execute("""
            SELECT p.recording_id, p.document, p.checksum, r.transcript_name
            FROM speaker_publications p JOIN recordings r ON r.id = p.recording_id
        """).fetchall()
        for identifier, pending, checksum, filename in rows:
            path = self.transcripts / filename
            if path.is_file() and digest(path) == checksum:
                serialized, invalidate_samples = json.loads(pending)
                db.execute("INSERT OR REPLACE INTO speaker_transcripts VALUES (?, ?, ?)",
                           (identifier, serialized, checksum))
                if invalidate_samples:
                    db.execute("DELETE FROM voice_samples WHERE recording_id = ?", (identifier,))
                    self._drop_empty_profiles(db)
            db.execute("DELETE FROM speaker_publications WHERE recording_id = ?", (identifier,))

    @staticmethod
    def _require_record(db: sqlite3.Connection, record: Recording) -> None:
        if db.execute("SELECT 1 FROM recordings WHERE id = ? AND transcript_name = ?",
                      (record.id, record.transcript_name)).fetchone() is None:
            raise ValueError("Запись уже удалена из истории.")

    @staticmethod
    def _drop_empty_profiles(db: sqlite3.Connection) -> None:
        db.execute("DELETE FROM voice_profiles WHERE id NOT IN (SELECT profile_id FROM voice_samples)")
        db.execute("DELETE FROM voice_sync WHERE sample NOT IN (SELECT id FROM voice_samples)")

    def profiles(self, *, compatible_only=True) -> list[dict]:
        with closing(sqlite3.connect(self.database)) as db:
            rows = db.execute("""
                SELECT p.id, p.name, s.id, s.vector, r.source_name
                FROM voice_profiles p JOIN voice_samples s ON s.profile_id = p.id
                JOIN recordings r ON r.id = s.recording_id
                WHERE s.version = ? OR ? ORDER BY p.name, s.rowid DESC
            """, (EMBEDDING_VERSION, not compatible_only))
            profiles = {}
            for identifier, name, sample, vector, source in rows:
                profile = profiles.setdefault(identifier, dict(id=identifier, name=name, samples=[], vectors=[]))
                profile["samples"].append((sample, source))
                profile["vectors"].append(json.loads(vector))
        return list(profiles.values())

    def relink_video(self, record: Recording, revision: str, video: Path) -> None:
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self._require_record(db, record)
            row = db.execute("SELECT document FROM speaker_transcripts WHERE recording_id = ?",
                             (record.id,)).fetchone()
            document = json.loads(row[0]) if row else None
            if not document or document["revision"] != revision:
                raise ValueError("Стенограмма изменилась во время проверки исходника.")
            document["video"] = str(video)
            db.execute("UPDATE speaker_transcripts SET document = ? WHERE recording_id = ?",
                       (json.dumps(document, ensure_ascii=False), record.id))

    def has_samples(self, identifier: str) -> bool:
        with closing(sqlite3.connect(self.database)) as db:
            return db.execute("SELECT 1 FROM voice_samples WHERE recording_id = ?", (identifier,)).fetchone() is not None

    def sampled_speakers(self, identifier: str) -> set[str]:
        with closing(sqlite3.connect(self.database)) as db:
            return {row[0] for row in db.execute(
                "SELECT DISTINCT speaker FROM voice_samples WHERE recording_id = ?", (identifier,),
            )}

    def save_sample(self, record: Recording, revision: str, speaker: str, profile: str | None,
                    name: str, vector: list, intervals: list, *, sync_scope: str | None = None,
                    contact: str | None = None, confirm_as: str | None = None) -> str:
        if contact and not sync_scope:
            raise ValueError("Для привязки голоса войдите в команду.")
        sample = uuid4().hex
        key = profile or uuid4().hex

        def insert(db):
            self._require_record(db, record)
            document = db.execute("SELECT document FROM speaker_transcripts WHERE recording_id = ?",
                                  (record.id,)).fetchone()
            if not document or json.loads(document[0])["revision"] != revision:
                raise ValueError("Разметка уже изменилась.")
            if profile is None:
                db.execute("INSERT INTO voice_profiles VALUES (?, ?)", (key, name))
            elif not db.execute("SELECT 1 FROM voice_profiles WHERE id = ? AND name = ?", (key, name)).fetchone():
                raise ValueError("Профиль больше не существует.")
            previous = db.execute("""
                SELECT intervals FROM voice_samples
                WHERE profile_id = ? AND recording_id = ? AND speaker = ? AND version = ?
            """, (key, record.id, speaker, EMBEDDING_VERSION))
            if any(json.loads(row[0]) == intervals for row in previous):
                raise ValueError("Эти фрагменты уже сохранены в профиле. Выберите другие реплики.")
            db.execute("INSERT INTO voice_samples VALUES (?, ?, ?, ?, ?, ?, ?)", (
                sample, key, record.id, speaker, EMBEDDING_VERSION,
                json.dumps(vector), json.dumps(intervals),
            ))
            self._drop_empty_profiles(db)
            if sync_scope is not None:
                db.execute("INSERT INTO voice_sync (sample, scope, contact) VALUES (?, ?, ?)",
                           (sample, sync_scope, contact))

        if confirm_as is not None:
            document = self.speaker_document(record.id)
            if not document or document["revision"] != revision or speaker not in document["labels"]:
                raise ValueError("Разметка уже изменилась.")
            document["names"][speaker] = clean_name(confirm_as)
            document["plain"] = False
            self.publish_speakers(record, document, revision, add_sample=insert)
        else:
            with closing(sqlite3.connect(self.database)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                insert(db)
        return sample

    def voice_sync_states(self) -> dict:
        with closing(sqlite3.connect(self.database)) as db:
            rows = db.execute("SELECT sample, scope, contact, status FROM voice_sync").fetchall()
        return {sample: dict(scope=scope, contact=contact, status=status) for sample, scope, contact, status in rows}

    def queue_voice_sync(self, sample: str, scope: str, contact: str | None = None) -> bool:
        with closing(sqlite3.connect(self.database)) as db, db:
            # A background sync may have matched this sample while the contact dialog was open.
            return db.execute("""
                INSERT INTO voice_sync (sample, scope, contact)
                SELECT id, ?, ? FROM voice_samples WHERE id = ? AND (? IS NULL OR version = ?)
                ON CONFLICT(sample) DO UPDATE SET scope = excluded.scope, contact = excluded.contact, status = 'queued'
                WHERE excluded.contact IS NOT NULL AND voice_sync.contact IS NULL
                  AND voice_sync.scope IN ('', excluded.scope)
                  AND voice_sync.status IN ('waiting_contact', 'ambiguous', 'queued', 'error')
            """, (scope, contact, sample, contact, EMBEDDING_VERSION)).rowcount == 1

    def set_voice_sync(self, sample: str, scope: str, contact: str | None, status: str) -> None:
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("""
                UPDATE voice_sync SET scope = ?, contact = ?, status = ? WHERE sample = ? AND scope IN ('', ?)
            """, (scope, contact, status, sample, scope))

    def voice_sample(self, identifier: str) -> dict | None:
        with closing(sqlite3.connect(self.database)) as db:
            row = db.execute("""
                SELECT s.recording_id, s.speaker, s.version, s.intervals, s.vector, p.name
                FROM voice_samples s JOIN voice_profiles p ON p.id = s.profile_id WHERE s.id = ?
            """, (identifier,)).fetchone()
        if row is None:
            return None
        record, speaker, version, intervals, vector, name = row
        return dict(record=record, speaker=speaker, version=version, intervals=json.loads(intervals),
                    vector=json.loads(vector), name=name)

    def rename_voice_profile(self, identifier: str, name: str) -> None:
        with closing(sqlite3.connect(self.database)) as db, db:
            if not db.execute("UPDATE voice_profiles SET name = ? WHERE id = ?",
                              (clean_name(name), identifier)).rowcount:
                raise ValueError("Голос уже удалён.")

    def forget_voices(self, *, profile: str | None = None, sample: str | None = None) -> None:
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if sample:
                db.execute("DELETE FROM voice_samples WHERE id = ?", (sample,))
            elif profile:
                db.execute("DELETE FROM voice_samples WHERE profile_id = ?", (profile,))
            else:
                db.execute("DELETE FROM voice_samples")
            self._drop_empty_profiles(db)

    def save_transcript(self, record: Recording, draft: Path) -> None:
        # Serialize publication with delete(), including the final file rename.
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self._require_record(db, record)
            self._write_transcript(record, draft)

    def _write_transcript(self, record: Recording, draft: Path) -> None:
        with tempfile.TemporaryDirectory(dir=self.transcripts) as directory:
            temporary = Path(directory) / "transcript.txt"
            shutil.copyfile(draft, temporary)
            temporary.replace(self.transcripts / record.transcript_name)

    def correct_plain_transcript(self, record: Recording, expected: str, line: int,
                                 start: int, end: int, corrected: str) -> None:
        path = self.transcripts / record.transcript_name
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self._require_record(db, record)
            raw = path.read_bytes()
            text = raw.decode("utf-8-sig")
            if text.replace("\r\n", "\n").replace("\r", "\n") != expected:
                raise ValueError("TXT изменён вне приложения. Откройте запись снова.")
            lines = text.splitlines(keepends=True)
            lines[line] = lines[line][:start] + corrected + lines[line][end:]
            encoding = "utf-8-sig" if raw.startswith(codecs.BOM_UTF8) else "utf-8"
            with tempfile.TemporaryDirectory(dir=self.transcripts) as directory:
                temporary = Path(directory) / "transcript.txt"
                temporary.write_bytes("".join(lines).encode(encoding))
                if path.read_bytes() != raw:
                    raise ValueError("TXT изменился во время сохранения.")
                temporary.replace(path)

    def save_note(self, identifier: str, note: str) -> None:
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE recordings SET note = ? WHERE id = ?", (note, identifier))

    def search(self, records: tuple[Recording, ...], terms: tuple[str, ...], cancelled: Event) -> dict[str, str]:
        matches = {}
        if not terms:
            return matches
        for record in records:
            if cancelled.is_set():
                break
            try:
                text = (self.transcripts / record.transcript_name).read_text(encoding="utf-8-sig")
            except (OSError, UnicodeError):
                continue
            normalized = search_text(text)
            if not all(term in normalized for term in terms):
                continue
            line = next((line for line in text.splitlines() if terms[0] in search_text(line)), "").strip()
            prefix, separator, spoken = line.partition("] ")
            if separator and prefix.startswith("[") and terms[0] in search_text(spoken):
                line = spoken
            start = max(0, search_text(line).find(terms[0]) - 30)
            matches[record.id] = ("…" if start else "") + line[start:]
        return matches

    def delete(self, identifier: str) -> None:
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT transcript_name, audio_name FROM recordings WHERE id = ?", (identifier,)).fetchone()
            if row is None:
                return
            self.pending_deletes.mkdir(exist_ok=True)
            moved = []
            try:
                names = [(row[0], self.transcripts, ".txt"), (row[1], self.audio, ".flac")]
                if row[1]:
                    names.extend((f"{Path(row[1]).stem}.{role}.flac", self.audio, ".flac")
                                 for role in ("mic", "output"))
                for name, directory, suffix in names:
                    if not name:
                        continue
                    if Path(name).name != name or Path(name).suffix != suffix:
                        raise ValueError("Некорректное имя файла записи.")
                    original = directory / name
                    if original.is_file():
                        staged = self.pending_deletes / name
                        original.replace(staged)
                        moved.append((original, staged))
                db.execute("DELETE FROM voice_samples WHERE recording_id = ?", (identifier,))
                self._drop_empty_profiles(db)
                db.execute("DELETE FROM speaker_publications WHERE recording_id = ?", (identifier,))
                db.execute("DELETE FROM speaker_transcripts WHERE recording_id = ?", (identifier,))
                db.execute("DELETE FROM recordings WHERE id = ?", (identifier,))
                db.commit()
            except (OSError, sqlite3.Error, ValueError):
                for original, staged in moved:
                    staged.replace(original)
                raise
            for _, staged in moved:
                try:
                    staged.unlink(missing_ok=True)
                except OSError:
                    # Retry cleanup at the next startup if the file is temporarily locked.
                    pass

    def _recover_deletes(self, db: sqlite3.Connection) -> None:
        if not self.pending_deletes.is_dir():
            return
        for staged in self.pending_deletes.iterdir():
            if not staged.is_file() or staged.suffix not in {".txt", ".flac"}:
                continue
            pattern = re.fullmatch(r"(.+)\.(mic|output)\.flac", staged.name)
            audio_name = f"{pattern[1]}.flac" if pattern else staged.name
            record = db.execute(
                "SELECT 1 FROM recordings WHERE transcript_name = ? OR audio_name = ?", (staged.name, audio_name),
            ).fetchone()
            original = (self.transcripts if staged.suffix == ".txt" else self.audio) / staged.name
            if record and not original.exists():
                original.parent.mkdir(exist_ok=True)
                staged.replace(original)
            else:
                try:
                    staged.unlink(missing_ok=True)
                except OSError:
                    pass
