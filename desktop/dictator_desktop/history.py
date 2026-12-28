import re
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


def search_text(text: str) -> str:
    return text.casefold().replace("ё", "е")


def search_terms(query: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(re.findall(r"\w+", search_text(query))))


class History:
    def __init__(self, data_dir: Path):
        self.transcripts = data_dir / "Transcripts"
        self.transcripts.mkdir(parents=True, exist_ok=True)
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
                    note TEXT NOT NULL DEFAULT ''
                )
            """)
            self._recover_deletes(db)

    def list(self) -> list[Recording]:
        with closing(sqlite3.connect(self.database)) as db:
            rows = db.execute("""
                SELECT id, source_name, created_at, transcript_name, note
                FROM recordings ORDER BY created_at DESC, rowid DESC
            """)
            return [Recording(*row) for row in rows]

    def save(self, source: Path, draft: Path) -> Recording:
        now = datetime.now().astimezone()
        identifier = uuid4().hex
        filename = f"{now:%Y-%m-%d_%H-%M-%S}_{source.stem[:64]}_{identifier[:8]}.txt"
        recording = Recording(identifier, source.name, now.isoformat(), filename, "")
        destination = self.transcripts / filename

        with tempfile.TemporaryDirectory(dir=self.transcripts) as directory:
            temporary = Path(directory) / "transcript.txt"
            temporary.write_bytes(draft.read_bytes())
            temporary.replace(destination)
            try:
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute("""
                        INSERT INTO recordings (id, source_name, created_at, transcript_name, note)
                        VALUES (?, ?, ?, ?, '')
                    """, (identifier, source.name, recording.created_at, filename))
            except sqlite3.Error:
                destination.unlink(missing_ok=True)
                raise
        return recording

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
            row = db.execute("SELECT transcript_name FROM recordings WHERE id = ?", (identifier,)).fetchone()
            if row is None:
                return
            name, = row
            if Path(name).name != name or Path(name).suffix != ".txt":
                raise ValueError("Некорректное имя файла стенограммы.")

            transcript = self.transcripts / name
            self.pending_deletes.mkdir(exist_ok=True)
            staged = self.pending_deletes / name
            try:
                transcript.replace(staged)
            except FileNotFoundError:
                if transcript.exists():
                    raise
            try:
                db.execute("DELETE FROM recordings WHERE id = ?", (identifier,))
                db.commit()
            except sqlite3.Error:
                if staged.is_file():
                    staged.replace(transcript)
                raise
            try:
                staged.unlink(missing_ok=True)
            except OSError:
                # Retry cleanup at the next startup if the file is temporarily locked.
                pass

    def _recover_deletes(self, db: sqlite3.Connection) -> None:
        if not self.pending_deletes.is_dir():
            return
        for staged in self.pending_deletes.glob("*.txt"):
            if not staged.is_file():
                continue
            record = db.execute("SELECT 1 FROM recordings WHERE transcript_name = ?", (staged.name,)).fetchone()
            transcript = self.transcripts / staged.name
            if record and not transcript.exists():
                staged.replace(transcript)
            else:
                try:
                    staged.unlink(missing_ok=True)
                except OSError:
                    pass
