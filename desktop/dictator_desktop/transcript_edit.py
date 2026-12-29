"""Correct the selected passage and remember the spelling for later transcripts."""

import sqlite3
from copy import deepcopy

from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QLineEdit

from .team_ui import save_dialog, text_label


def selected_passage(cursor, text, document):
    """Return a source row, Python string offset and phrase for one visible selection."""
    selection = cursor.selectedText()
    spoken = selection.strip()
    if not spoken or any(separator in selection for separator in ("\u2028", "\u2029")):
        raise ValueError("Выделите текст внутри одной реплики.")
    block = cursor.document().findBlock(cursor.selectionStart())
    if document:
        # The playback link carries the original row index even under a speaker filter.
        index = int(block.begin().fragment().charFormat().anchorHref().removeprefix("play/"))
        row = document["rows"][index]
        if row.get("echo"):
            raise ValueError("Выберите исходную реплику. Повтор из-за эха пропускается при экспорте.")
        line = body = row["text"]
    else:
        visible = 0
        for index, line in enumerate(text.splitlines()):
            if not line.strip():
                continue
            if visible == block.blockNumber():
                break
            visible += 1
        else:
            raise ValueError("Стенограмма изменилась. Откройте запись снова.")
        prefix, separator, body = line.partition("] ")
        if not separator or not prefix.startswith("["):
            body = line

    # Qt cursor positions count UTF-16 code units. Count the prefix in Python characters instead.
    before = QTextCursor(block)
    before.setPosition(cursor.selectionStart(), QTextCursor.MoveMode.KeepAnchor)
    start = len(before.selectedText()) + len(selection) - len(selection.lstrip())
    offset = start - (len(block.text()) - len(body))
    if offset < 0 or not body.startswith(spoken, offset):
        raise ValueError("Выделите только текст реплики без времени и имени участника.")
    return index, len(line) - len(body) + offset, spoken


def correct_selection(window):
    record = window.records.get(window.selected)
    if not record or not window.transcript_text:
        return
    document = window.voice_document
    text = window.transcript_text
    try:
        index, start, spoken = selected_passage(window.transcript.textCursor(), text, document)
    except ValueError as error:
        window.detail_notice.setText(str(error))
        return

    dialog, form, save, status = save_dialog(window, "Исправить и запомнить", "Сохранить")
    field = QLineEdit(spoken)
    field.selectAll()
    form.addRow("В стенограмме", text_label(spoken))
    form.addRow("Исправить на", field)

    def validate(value):
        value = value.strip()
        multi_line = len(value.splitlines()) > 1
        status.setText("Запишите исправление в одну строку." if multi_line else "")
        save.setEnabled(bool(value) and value != spoken and not multi_line)

    save.setEnabled(False)
    field.textChanged.connect(validate)
    save.clicked.connect(dialog.accept)
    accepted = dialog.exec()
    corrected = field.text().strip()
    dialog.deleteLater()
    if not accepted:
        return

    end = start + len(spoken)
    scroll = window.transcript.verticalScrollBar().value()
    try:
        if document:
            updated = deepcopy(document)
            row = updated["rows"][index]
            row["text"] = row["text"][:start] + corrected + row["text"][end:]
            window.history.publish_speakers(record, updated, document["revision"])
        else:
            window.history.correct_plain_transcript(record, text, index, start, end, corrected)
    except (OSError, sqlite3.Error, ValueError) as error:
        window.detail_notice.setText(f"Не удалось сохранить исправление. {error}")
        return

    window.display_transcript(record)
    window.transcript.verticalScrollBar().setValue(scroll)
    window.queue_search()
    try:
        window.personal_glossary.remember(spoken, corrected)
    except (OSError, ValueError) as error:
        window.detail_notice.setText(f"Текст исправлен. Не удалось добавить замену в личный словарь. {error}")
    else:
        window.refresh_personal_glossary()
        window.detail_notice.setText("Текст исправлен. Замена сохранена в личном словаре.")
