"""Corrections saved on this computer in the standard Dictator glossary format."""

import json
import unicodedata
from pathlib import Path
from tempfile import TemporaryDirectory

from .glossary import PERSONAL_GLOSSARY_FILENAME, GlossaryEntry, parse_glossary, spelling_key


class PersonalGlossary:
    def __init__(self, data_dir: Path):
        self.path = data_dir / PERSONAL_GLOSSARY_FILENAME

    def entries(self) -> list[GlossaryEntry]:
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            return []
        return parse_glossary(raw)[1]

    def remember(self, spoken: str, corrected: str) -> None:
        spoken, corrected = spoken.strip(), corrected.strip()
        for value in (spoken, corrected):
            if not value or any(unicodedata.category(char) in {"Cc", "Cs", "Zl", "Zp"} for char in value):
                raise ValueError("Для словаря выделите непустую фразу в одну строку.")
        if spoken == corrected:
            return
        source, target = spelling_key(spoken), spelling_key(corrected)
        aliases = {source: spoken}
        retained = []
        for entry in self.entries():
            # Editing a previous correction also updates the original spoken variants.
            if spelling_key(entry["term"]) in (source, target):
                for alias in entry.get("variants", []):
                    aliases.setdefault(spelling_key(alias), alias)
                continue
            variants = [alias for alias in entry.get("variants", []) if spelling_key(alias) not in (source, target)]
            if variants or not entry.get("variants"):
                retained.append({**entry, "variants": variants})
        retained.append({"term": corrected, "variants": list(aliases.values()), "exact_only": True})
        self._write(self.path, retained)

    def remove(self, term: str) -> None:
        remaining = [entry for entry in self.entries() if entry["term"] != term]
        if remaining:
            self._write(self.path, remaining)
        else:
            self.path.unlink(missing_ok=True)

    def export(self, destination: Path) -> None:
        entries = self.entries()
        if not entries:
            raise ValueError("Личный словарь пока пуст.")
        self._write(destination, entries)

    @staticmethod
    def _write(path: Path, entries: list[GlossaryEntry]) -> None:
        raw = json.dumps({"version": 1, "name": "Личный словарь", "terms": entries},
                         ensure_ascii=False, indent=2).encode("utf-8")
        parse_glossary(raw)
        with TemporaryDirectory(dir=path.parent) as folder:
            staged = Path(folder) / path.name
            staged.write_bytes(raw)
            staged.replace(path)
