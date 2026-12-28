import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from cryptography.fernet import Fernet
from dictator_desktop.glossary import GlossaryMatcher, combine_glossaries
from dictator_desktop.runtime import Runtime, Task
from dictator_desktop.team_client import TeamCache, server_address


class TeamDesktopTests(unittest.TestCase):
    def test_address_restricts_http_and_credentials(self):
        for url in ("http://example.test", "https://user:secret@example.test", "https://example.test/api"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                server_address(url)
        self.assertEqual(server_address("http://127.0.0.1:8080/"), "http://127.0.0.1:8080")

    def test_private_cache_is_encrypted_and_memory_fallback_does_not_persist(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "team.sqlite3"
            cache = TeamCache(path)
            cache.put("drafts", {"name": "temporary-only-test"}, private=True)
            self.assertIsNone(TeamCache(path).get("drafts", private=True))
            cache.cipher = Fernet(Fernet.generate_key())
            cache.private_memory.clear()
            cache.put("drafts", {"name": "private-contact-test"}, private=True)
            self.assertNotIn(b"private-contact-test", path.read_bytes())
            self.assertEqual(cache.get("drafts", private=True)["name"], "private-contact-test")
            cache.clear()
            self.assertIsNone(cache.get("drafts", private=True))

    def test_three_layers_preserve_local_exact_flags_and_task_snapshot(self):
        built = [{"term": "Тензум ИТ", "variants": ["тен зум", "тензум ит"]}]
        local = [{"term": "Тензум Локально", "variants": ["ТЕН-ЗУМ"]}]
        team = [{"term": "Тензум", "variants": ["тен зум", "тензум ком"], "exact_only": False}]
        merged = combine_glossaries(built, local, team)
        matcher = GlossaryMatcher(merged)
        self.assertEqual(matcher.apply("тен зум"), "Тензум Локально")
        self.assertEqual(matcher.apply("тензум ком"), "Тензум")
        self.assertEqual(matcher.apply("тензум ит"), "Тензум ИТ")
        self.assertFalse(next(entry for entry in merged if entry["term"] == "Тензум")["exact_only"])
        with TemporaryDirectory() as directory:
            runtime = Runtime(Path(directory))
            runtime.team_glossary = (7, team)
            first = Task()
            runtime.capture_glossary(first)
            runtime.team_glossary = (8, local)
            self.assertEqual(first.team_glossary_revision, 7)
            self.assertEqual(GlossaryMatcher(runtime.capture_glossary(first)).apply("тензум ком"), "Тензум")
            second = Task()
            self.assertEqual(GlossaryMatcher(runtime.capture_glossary(second)).apply("тен зум"), "Тензум Локально")
            self.assertEqual(second.team_glossary_revision, 8)
