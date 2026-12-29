"""Review and share the user's transcript corrections."""

from pathlib import Path

from PySide6.QtWidgets import QDialog, QFileDialog, QHBoxLayout, QMessageBox, QVBoxLayout

from .glossary import phrase_words
from .team_ui import YES, action, text_label
from .ui import catalog_selection, catalog_table, fill_catalog_table


class PersonalGlossaryControls:
    def refresh_personal_glossary(self):
        try:
            count = len(self.personal_glossary.entries())
        except (OSError, ValueError) as error:
            self.personal_glossary_status.setText(f"Ошибка чтения. {error}")
            self.personal_glossary_open.setEnabled(False)
            return
        self.personal_glossary_status.setText(
            f"Терминов — {count}" if count else "Выделите фразу в стенограмме и нажмите «Исправить»."
        )
        self.personal_glossary_open.setEnabled(bool(count))

    def open_personal_glossary(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Личный словарь")
        dialog.resize(760, 450)
        layout = QVBoxLayout(dialog)
        table = catalog_table("Личные исправления", ("Распознано", "Исправлено"))
        entries = {}
        layout.addWidget(table, 1)
        status = text_label("Экспорт сохранит все исправления в JSON. Получатель сможет загрузить его в разделе «Словарь».",
                            muted=True)
        layout.addWidget(status)

        def refresh():
            try:
                entries.clear()
                entries.update((entry["term"], entry) for entry in self.personal_glossary.entries())
            except (OSError, ValueError) as error:
                QMessageBox.warning(dialog, "Личный словарь", str(error))
                dialog.reject()
                return False
            rows = [(term, (", ".join(entries[term].get("variants", [])), term)) for term in reversed(entries)]
            fill_catalog_table(table, rows)
            return bool(rows)

        def remove():
            term = catalog_selection(table)
            if not term or QMessageBox.question(dialog, "Личный словарь", "Удалить выбранное правило замены?") != YES:
                return
            try:
                self.personal_glossary.remove(term)
            except (OSError, ValueError) as error:
                status.setText(str(error))
                return
            self.refresh_personal_glossary()
            if not refresh():
                dialog.accept()

        def export():
            filename, _ = QFileDialog.getSaveFileName(dialog, "Поделиться словарём", "dictator-personal.json",
                                                      "Словарь JSON (*.json)")
            if not filename:
                return
            try:
                self.personal_glossary.export(Path(filename))
            except (OSError, ValueError) as error:
                status.setText(str(error))
                return
            status.setText(f"Словарь сохранён в {filename}")

        def propose():
            if not self.team.token:
                status.setText("Войдите в разделе «Команда», чтобы предложить исправление.")
                return
            entry = entries[catalog_selection(table)]
            variants = entry.get("variants", [])
            if len(variants) > 50 or any(len(s) > 160 or not phrase_words(s) for s in (entry["term"], *variants)):
                status.setText("Сервер не поддерживает это написание или длину фразы. Поделитесь через экспорт JSON.")
                return
            if self.propose_term(entry=entry):
                status.setText("Выбранное исправление отправлено администратору команды.")

        toolbar = QHBoxLayout()
        toolbar.addWidget(action("Удалить", remove, "danger"))
        toolbar.addStretch()
        toolbar.addWidget(action("Предложить команде…", propose))
        toolbar.addWidget(action("Экспорт JSON…", export, "primary"))
        toolbar.addWidget(action("Закрыть", dialog.accept))
        layout.addLayout(toolbar)
        if refresh():
            dialog.exec()
