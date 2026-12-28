import sqlite3
import tempfile
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import uuid4


@dataclass(frozen=True)
class Recording:
    id: str
    source_name: str
    created_at: str
    transcript_name: str
    note: str


class History:
    def __init__(self, data_dir: Path):
        self.transcripts = data_dir / "Transcripts"
        self.transcripts.mkdir(parents=True, exist_ok=True)
        self.database = data_dir / "history.sqlite3"
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS recordings (
                    id TEXT PRIMARY KEY,
                    source_name TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    transcript_name TEXT NOT NULL UNIQUE,
                    note TEXT NOT NULL DEFAULT ''
                )
            """)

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
