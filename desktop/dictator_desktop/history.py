import re
import shutil
import sqlite3
import tempfile
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from threading import Event
from uuid import uuid4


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
            self._recover_deletes(db)

    def list(self) -> list[Recording]:
        with closing(sqlite3.connect(self.database)) as db:
            rows = db.execute("""
                SELECT id, source_name, created_at, transcript_name, note, audio_name
                FROM recordings ORDER BY created_at DESC, rowid DESC
            """)
            return [Recording(*row) for row in rows]

    def save(self, source: Path, draft: Path) -> Recording:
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
        except sqlite3.Error:
            (self.transcripts / filename).unlink(missing_ok=True)
            raise
        return recording

    def save_meeting(self, identifier: str, started_at: datetime, audio: Path) -> Recording:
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
            moved = not destination.is_file()
            if moved:
                audio.replace(destination)
            try:
                db.execute("""
                    INSERT INTO recordings (id, source_name, created_at, transcript_name, audio_name)
                    VALUES (?, ?, ?, ?, ?)
                """, (record.id, record.source_name, record.created_at, record.transcript_name, record.audio_name))
                db.commit()
            except sqlite3.Error:
                if moved:
                    destination.replace(audio)
                raise
        return record

    def save_transcript(self, record: Recording, draft: Path) -> None:
        # Serialize publication with delete(), including the final file rename.
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            exists = db.execute(
                "SELECT 1 FROM recordings WHERE id = ? AND transcript_name = ?",
                (record.id, record.transcript_name),
            ).fetchone()
            if not exists:
                raise ValueError("Запись уже удалена из истории.")
            self._write_transcript(record, draft)

    def _write_transcript(self, record: Recording, draft: Path) -> None:
        with tempfile.TemporaryDirectory(dir=self.transcripts) as directory:
            temporary = Path(directory) / "transcript.txt"
            shutil.copyfile(draft, temporary)
            temporary.replace(self.transcripts / record.transcript_name)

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
                for name, directory, suffix in zip(row, (self.transcripts, self.audio), (".txt", ".flac"), strict=True):
                    if not name:
                        continue
                    if Path(name).name != name or Path(name).suffix != suffix:
                        raise ValueError("Некорректное имя файла записи.")
                    original = directory / name
                    if original.is_file():
                        staged = self.pending_deletes / name
                        original.replace(staged)
                        moved.append((original, staged))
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
            record = db.execute(
                "SELECT 1 FROM recordings WHERE transcript_name = ? OR audio_name = ?", (staged.name, staged.name)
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
