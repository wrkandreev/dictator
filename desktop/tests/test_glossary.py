import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QFileDialog, QMessageBox, QPushButton

from dictator_desktop.app import DictatorWindow
from dictator_desktop.glossary import (
    AGENT_PROMPT, DEFAULT_IT_GLOSSARY, GLOSSARY_FILENAME, GlossaryMatcher, combine_glossaries, parse_glossary,
)
from dictator_desktop.personal_glossary import PersonalGlossary
from dictator_desktop.runtime import Runtime, Task


class GlossaryMatcherTests(unittest.TestCase):
    def test_personal_corrections_retarget_spoken_forms_and_survive_export(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            personal = PersonalGlossary(root)
            runtime = Runtime(root)
            runtime.team_glossary = (7, [{"term": "Тензум", "variants": ["тен зум"]}])
            before = runtime.capture_glossary(Task())
            personal.remember("Тензум", "АО «Тензум»")
            personal.remember("Тен зумм", "АО «Тензум»")
            personal.remember("АО «Тензум»", "Тензум ИТ")
            personal.remember("тен-зумм", "Тензум ИТ")
            after = runtime.glossary_terms()
            self.assertEqual(GlossaryMatcher(before).apply("тен зум"), "Тензум")
            self.assertEqual(GlossaryMatcher(after).apply("тен зум, ТЕНЗУМ и АО «Тензум»."),
                             "Тензум ИТ, Тензум ИТ и Тензум ИТ.")
            path = root / "export.json"
            personal.export(path)
            _, terms = parse_glossary(path.read_bytes())
            self.assertEqual(len(terms), 1)
            self.assertEqual(GlossaryMatcher(terms).apply("тен зумм"), "Тензум ИТ")
            self.assertNotIn("тен зум", terms[0]["variants"])
            personal.remember("тен зумм", "Другой термин")
            self.assertEqual(GlossaryMatcher(runtime.glossary_terms()).apply("тен зумм, тен зум"),
                             "Другой термин, Тензум ИТ")
            runtime.personal_glossary_enabled = False
            self.assertEqual(GlossaryMatcher(runtime.glossary_terms()).apply("тен зум"), "Тензум")

    def test_default_glossary_and_corporate_precedence(self):
        _, built_in = parse_glossary(DEFAULT_IT_GLOSSARY.read_bytes())
        self.assertTrue({"SSH", "Claude Code", "Codex"} <= {entry["term"] for entry in built_in})
        original = GlossaryMatcher(built_in)
        self.assertEqual(original.apply("Использую клод код."), "Использую Claude Code.")
        default = [{"term": "SSH", "variants": ["эс эс аш"]}]
        custom = [{"term": "Внутренний SSH", "variants": ["эс эс аш"]}]
        combined = GlossaryMatcher(combine_glossaries(default, custom))
        self.assertEqual(combined.apply("эс эс аш, SSH"), "Внутренний SSH, SSH")

    def test_runtime_applies_only_enabled_glossaries_and_terms(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            runtime = Runtime(root)
            runtime.tools.mkdir()
            (root / GLOSSARY_FILENAME).write_text(json.dumps({
                "version": 1, "name": "Платформа", "terms": [{"term": "Billing Core"}],
            }), encoding="utf-8")
            audio, transcript = root / "audio.wav", root / "transcript.txt"
            sent = set()

            def read_snapshot(command, *_):
                sent.clear()
                if "--glossary" in command:
                    path = Path(command[command.index("--glossary") + 1])
                    _, entries = parse_glossary(path.read_bytes())
                    sent.update(entry["term"] for entry in entries)
                transcript.write_text("Test", encoding="utf-8")

            task = Task()
            with patch.object(task, "run", side_effect=read_snapshot):
                runtime.glossary_options = (True, True, frozenset({"SSH"}))
                runtime.recognize_audio(audio, transcript, task, lambda *_: None)
                self.assertIn("Claude Code", sent)
                self.assertIn("Billing Core", sent)
                self.assertNotIn("SSH", sent)
                runtime.glossary_options = (False, True, frozenset())
                runtime.recognize_audio(audio, transcript, task, lambda *_: None)
                self.assertEqual(sent, {"Billing Core"})
                runtime.glossary_options = (False, False, frozenset())
                runtime.recognize_audio(audio, transcript, task, lambda *_: None)
                self.assertFalse(sent)

    def test_explicit_alias_uses_canonical_spelling_at_word_boundaries(self):
        matcher = GlossaryMatcher([
            {"term": "Billing Core", "variants": ["биллинг кор"]},
            {"term": "C++"},
        ])
        self.assertEqual(
            matcher.apply("В биллинг-кор, в биллинг корп и в c++.", ["ignored"], [-2]),
            "В Billing Core, в биллинг корп и в C++.",
        )
        self.assertEqual(matcher.apply("Биллинг. Кор будет позже."), "Биллинг. Кор будет позже.")

    def test_similar_names_require_low_token_confidence(self):
        matcher = GlossaryMatcher([{"term": "Белоусов"}, {"term": "NordLink"}, {"term": "Мира"}])
        text = "Белоузов открыл Нордлинк. Позвонили Белоусову и Мише."
        tokens = [" Бело", "узов", " открыл", " Норд", "линк", ". Позвонили ", "Белоусову", " и ", "Мише", "."]
        self.assertEqual(matcher.apply(text, tokens, [-0.05] * len(tokens)), text)
        self.assertEqual(matcher.apply(text, tokens, [-1.0] + [-0.05] * (len(tokens) - 1)), text)
        self.assertEqual(matcher.apply(text), text)
        self.assertEqual(
            matcher.apply(text, tokens, [-1.0] * len(tokens)),
            "Белоусов открыл NordLink. Позвонили Белоусову и Мише.",
        )

    def test_ambiguous_names_and_aliases_are_kept(self):
        matcher = GlossaryMatcher([
            {"term": "Белоусов", "variants": ["БС"]},
            {"term": "Белоуков", "variants": ["БС"]},
            {"term": "Связь", "variants": ["СВ"], "ambiguous": True},
        ])
        text = "Белоузов позвонил в БС и СВ."
        tokens = [" Белоузов", " позвонил", " в", " БС", " и", " СВ", "."]
        self.assertEqual(matcher.apply(text, tokens, [-1.0] * len(tokens)), text)


class GlossaryWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_personal_glossary_shares_only_the_selected_rule_with_the_team(self):
        with TemporaryDirectory() as directory, patch.object(QTimer, "singleShot"):
            root = Path(directory)
            w = DictatorWindow(root)
            self.addCleanup(w.deleteLater)
            w.personal_glossary.remember("мой тест", "МойТест")
            w.personal_glossary.remember("тен зум", "Тензум")
            w.refresh_personal_glossary()
            w.team.token = "fixture"
            path = root / "shared.json"

            def share(dialog):
                if dialog.windowTitle() == "Личный словарь":
                    actions = {button.text(): button for button in dialog.findChildren(QPushButton)}
                    actions["Экспорт JSON…"].click()
                    actions["Предложить команде…"].click()
                else:
                    dialog.findChild(QDialogButtonBox).buttons()[0].click()
                return dialog.result()

            def request(method, route, callback, **kwargs):
                self.assertEqual((method, route), ("POST", "proposals"))
                self.assertEqual(kwargs["data"], {"kind": "term", "data": {
                    "term": "Тензум", "variants": ["тен зум"], "description": "", "exact_only": True,
                }})
                callback({})

            with (patch.object(QDialog, "exec", share), patch.object(w.team, "request", side_effect=request) as transport,
                  patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), ""))):
                w.personal_glossary_open.click()
            transport.assert_called_once()
            self.assertEqual(parse_glossary(path.read_bytes())[1], w.personal_glossary.entries())
            self.assertEqual(len(w.personal_glossary.entries()), 2)

    def test_switches_and_term_selection_survive_restart(self):
        with TemporaryDirectory() as directory, patch.object(QTimer, "singleShot"):
            root = Path(directory)
            window = DictatorWindow(root)
            self.assertTrue(window.default_glossary_enabled.isChecked())
            window.default_glossary_enabled.click()
            window.custom_glossary_enabled.setChecked(False)
            self.assertFalse(window.runtime.glossary_options[0])

            def disable_ssh(dialog):
                from PySide6.QtCore import Qt
                from PySide6.QtWidgets import QListWidget

                terms = dialog.findChild(QListWidget)
                ssh, = terms.findItems("SSH", Qt.MatchFlag.MatchExactly)
                ssh.setCheckState(Qt.CheckState.Unchecked)
                return QDialog.DialogCode.Accepted

            with patch.object(QDialog, "exec", new=disable_ssh):
                window.choose_default_terms()
            window.settings.sync()
            reopened = DictatorWindow(root)
            self.assertFalse(reopened.default_glossary_enabled.isChecked())
            self.assertFalse(reopened.custom_glossary_enabled.isChecked())
            self.assertEqual(reopened.runtime.glossary_options[2], frozenset({"SSH"}))
            window.close()
            reopened.close()

    def test_import_restart_invalid_replacement_and_deletion(self):
        with TemporaryDirectory() as directory, patch.object(QTimer, "singleShot"):
            root = Path(directory)
            source = root / "wiki-export.json"
            original = json.dumps({
                "version": 1,
                "name": "Платформа",
                "terms": [{"term": "Billing Core", "variants": ["Биллинг Кор"]}],
            }, ensure_ascii=False).encode("utf-8-sig")
            source.write_bytes(original)
            window = DictatorWindow(root)
            window.nav_glossary.click()
            self.assertIs(window.pages.currentWidget(), window.glossary_page)
            window.glossary_copy.click()
            self.assertEqual(self.app.clipboard().text(), AGENT_PROMPT)
            with patch.object(QFileDialog, "getOpenFileName", return_value=(str(source), "")):
                window.glossary_load.click()
            self.assertEqual(window.glossary_name.text(), "Платформа")
            self.assertEqual(window.glossary_status.text(), "Терминов в словаре — 1")
            window.close()

            reopened = DictatorWindow(root)
            reopened.nav_glossary.click()
            self.assertEqual(reopened.glossary_name.text(), "Платформа")
            broken = root / "invalid.json"
            broken.write_text('{"version": 1, "name": "Другой", "terms": [{}]}', encoding="utf-8")
            with (
                patch.object(QFileDialog, "getOpenFileName", return_value=(str(broken), "")),
                patch.object(QMessageBox, "warning") as warning,
            ):
                reopened.glossary_load.click()
                warning.assert_called_once()
            self.assertEqual(reopened.glossary_path.read_bytes(), original)
            replacement = root / "updated.json"
            replacement.write_bytes(original.decode("utf-8-sig").replace("Платформа", "Новый словарь").encode("utf-8"))
            with patch.object(QFileDialog, "getOpenFileName", return_value=(str(replacement), "")):
                reopened.glossary_load.click()
            self.assertEqual(reopened.glossary_name.text(), "Новый словарь")
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
                reopened.glossary_delete.click()
            self.assertTrue(reopened.glossary_path.is_file())
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
                reopened.glossary_delete.click()
            self.assertFalse(reopened.glossary_path.exists())
            self.assertTrue(reopened.glossary_delete.isHidden())
            self.assertEqual(source.read_bytes(), original)
            reopened.close()
