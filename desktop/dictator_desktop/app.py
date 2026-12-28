import os
import queue
import sqlite3
import sys
import threading
import time
from datetime import datetime
from html import escape
from pathlib import Path

from PySide6.QtCore import QLockFile, QSize, QStandardPaths, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMainWindow, QMenu, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
    QSizePolicy, QStackedWidget, QTextBrowser, QVBoxLayout, QWidget,
)

from dictator_desktop.history import History, Recording, search_terms
from dictator_desktop.runtime import Cancelled, MeetingResult, Runtime, Task
from dictator_desktop.ui import ACCENT, INK, STYLE, DropArea, HistoryRow, icon


CENTER = Qt.AlignmentFlag.AlignHCenter
LEFT = Qt.AlignmentFlag.AlignLeft
MEETING_JOBS = {"meeting_devices", "meeting", "meeting_recover", "meeting_retry"}


def label(text: str = "", style: str = "", muted: bool = False) -> QLabel:
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setObjectName(style)
    widget.setProperty("muted", muted)
    return widget


def button(text: str, action, style: str = "", glyph: str | None = None) -> QPushButton:
    widget = QPushButton(text)
    widget.setObjectName(style)
    widget.clicked.connect(action)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    if glyph:
        color = {"nav": "#e0ece4", "danger": "#943d36", "primary": "#ffffff"}.get(style, ACCENT)
        widget.setIcon(icon(glyph, color))
        widget.setIconSize(QSize(17, 17))
    return widget


def column(widget: QWidget, margins: tuple[int, int, int, int], spacing: int) -> QVBoxLayout:
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    return layout


def format_date(record: Recording) -> str:
    return datetime.fromisoformat(record.created_at).astimezone().strftime("%d.%m.%Y  ·  %H:%M")


def transcript_html(text: str) -> str:
    parts = []
    for line in text.splitlines():
        if not line.strip():
            continue
        prefix, separator, body = line.partition("] ")
        if separator and prefix.startswith("["):
            timestamp = escape(prefix[1:])
            paragraph = (
                f'<span style="font-family: Consolas; color: {ACCENT}; font-size: 13px">'
                f'{timestamp}</span>&nbsp;&nbsp; {escape(body)}'
            )
        else:
            paragraph = escape(line)
        parts.append(f'<p style="margin-top: 0; margin-bottom: 16px; line-height: 145%">{paragraph}</p>')
    return f'<body style="color: {INK}; font-family: Segoe UI; font-size: 15px">{"".join(parts)}</body>'


class DictatorWindow(QMainWindow):
    def __init__(self, data_dir: Path):
        super().__init__()
        self.history = History(data_dir)
        self.runtime = Runtime(data_dir)
        self.events = queue.Queue()
        self.task: Task | None = None
        self.operation = ""
        self.ready = False
        self.closing = False
        self.error = ""
        self.records: dict[str, Recording] = {}
        self.selected: str | None = None
        self.transcript_text = ""
        self.search_version = 0
        self.search_cancel: threading.Event | None = None
        self.meeting_stop: threading.Event | None = None
        self.meeting_started: float | None = None
        self.meeting_saved: Recording | None = None
        self.meeting_error = ""
        self.devices_requested = False

        self.setWindowTitle("Dictator")
        self.setWindowIcon(icon("brand"))
        self.resize(1152, 754)
        self.setMinimumSize(840, 590)
        font = QFont("Segoe UI")
        font.setPixelSize(14)
        self.setFont(font)
        self.setStyleSheet(STYLE)
        self.build()
        self.search_timer = QTimer(self)
        self.search_timer.setSingleShot(True)
        self.search_timer.timeout.connect(self.start_search)
        self.load_history()
        self.navigate(self.upload_page)

        self.shortcut_open = QShortcut(QKeySequence.StandardKey.Open, self)
        self.shortcut_open.activated.connect(self.choose_file)
        self.shortcut_save = QShortcut(QKeySequence.StandardKey.Save, self)
        self.shortcut_save.activated.connect(self.save_note)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(60)
        QTimer.singleShot(0, self.prepare)

    def build(self) -> None:
        shell = QWidget()
        row = QHBoxLayout(shell)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addWidget(self.build_rail())
        self.pages = QStackedWidget()
        self.pages.setObjectName("pages")
        self.upload_page = self.build_upload()
        self.meeting_page = self.build_meeting() if self.nav_meeting is not None else None
        self.history_page = self.build_history()
        self.detail_page = self.build_detail()
        for page in (self.upload_page, self.meeting_page, self.history_page, self.detail_page):
            if page is not None:
                self.pages.addWidget(page)
        row.addWidget(self.pages, 1)
        self.setCentralWidget(shell)

    def build_rail(self) -> QFrame:
        rail = QFrame()
        rail.setObjectName("rail")
        rail.setFixedWidth(204)
        layout = column(rail, (16, 25, 16, 19), 8)
        brand = QHBoxLayout()
        brand.setContentsMargins(7, 0, 0, 0)
        brand.setSpacing(10)
        mark = QFrame()
        mark.setObjectName("brandMark")
        mark.setFixedSize(34, 34)
        mark_layout = column(mark, (0, 0, 0, 0), 0)
        logo = label()
        logo.setPixmap(icon("brand", "#eef9f0").pixmap(19))
        mark_layout.addWidget(logo, 0, Qt.AlignmentFlag.AlignCenter)
        brand.addWidget(mark)
        brand.addWidget(label("Dictator", "brand"), 1)
        layout.addLayout(brand)
        layout.addSpacing(23)

        self.nav_upload = button("Новая запись", lambda: self.navigate(self.upload_page), "nav", "add")
        self.nav_meeting = (
            button("Встреча", self.open_meeting, "nav", "microphone")
            if sys.platform in {"win32", "linux"} else None
        )
        self.nav_history = button("История", lambda: self.navigate(self.history_page), "nav", "history")
        for item in (self.nav_upload, self.nav_meeting, self.nav_history):
            if item is not None:
                item.setCheckable(True)
                layout.addWidget(item)
        layout.addStretch()
        self.rail_activity = label(style="railActivity")
        self.rail_activity.setWordWrap(True)
        self.rail_activity.hide()
        layout.addWidget(self.rail_activity)
        rule = QFrame()
        rule.setObjectName("railRule")
        rule.setFixedHeight(1)
        layout.addWidget(rule)
        layout.addWidget(button("Папка стенограмм", self.open_folder, "nav", "folder"))
        return rail

    def build_upload(self) -> QWidget:
        page = QWidget()
        layout = column(page, (38, 34, 38, 24), 19)
        layout.addWidget(label("Новая стенограмма", "pageTitle"))
        self.drop = DropArea()
        self.drop.file_dropped.connect(lambda path: self.start_video(Path(path)))
        self.drop.setMinimumHeight(340)
        card = column(self.drop, (28, 20, 28, 20), 0)
        self.upload_states = QStackedWidget()
        card.addWidget(self.upload_states)
        layout.addWidget(self.drop, 1)

        idle = QWidget()
        idle_layout = column(idle, (0, 0, 0, 0), 0)
        idle_layout.addStretch()
        mark = QFrame()
        mark.setObjectName("uploadMark")
        mark.setFixedSize(56, 56)
        mark_layout = column(mark, (0, 0, 0, 0), 0)
        glyph = label()
        glyph.setPixmap(icon("upload").pixmap(27))
        mark_layout.addWidget(glyph, 0, Qt.AlignmentFlag.AlignCenter)
        idle_layout.addWidget(mark, 0, CENTER)
        idle_layout.addSpacing(16)
        idle_layout.addWidget(label("Перетащите видео сюда", "cardTitle"), 0, CENTER)
        idle_layout.addSpacing(6)
        idle_layout.addWidget(label("MP4, MOV, MKV, AVI, WebM", "small", True), 0, CENTER)
        idle_layout.addSpacing(23)
        self.choose_button = button("Выбрать видео", self.choose_file, "primary")
        self.choose_button.setMinimumWidth(146)
        self.choose_button.setEnabled(False)
        idle_layout.addWidget(self.choose_button, 0, CENTER)
        idle_layout.addStretch()
        self.upload_states.addWidget(idle)

        busy = QWidget()
        busy_layout = column(busy, (0, 0, 0, 0), 0)
        busy_layout.addStretch()
        self.job_title = label("Подготовка приложения", "cardTitle")
        busy_layout.addWidget(self.job_title, 0, CENTER)
        self.job_filename = label(muted=True)
        self.job_filename.setWordWrap(True)
        self.job_filename.setAlignment(CENTER)
        self.job_filename.setMaximumWidth(420)
        busy_layout.addSpacing(6)
        busy_layout.addWidget(self.job_filename, 0, CENTER)
        busy_layout.addSpacing(26)
        meter = QWidget()
        meter.setMaximumWidth(400)
        meter_layout = column(meter, (0, 0, 0, 0), 9)
        meter_labels = QHBoxLayout()
        self.job_stage = label(muted=True)
        self.job_stage.setWordWrap(True)
        meter_labels.addWidget(self.job_stage, 1)
        self.job_percent = label(style="percent")
        meter_labels.addWidget(self.job_percent)
        meter_layout.addLayout(meter_labels)
        self.progress = QProgressBar()
        self.progress.setFixedHeight(6)
        self.progress.setTextVisible(False)
        meter_layout.addWidget(self.progress)
        busy_layout.addWidget(meter, 0, Qt.AlignmentFlag.AlignHCenter)
        meter.setMinimumWidth(330)
        busy_layout.addSpacing(24)
        self.cancel_button = button("Отменить", self.cancel)
        busy_layout.addWidget(self.cancel_button, 0, CENTER)
        busy_layout.addStretch()
        self.upload_states.addWidget(busy)

        footer = QHBoxLayout()
        self.upload_notice = label("Распознавание выполняется на этом компьютере.", "small", True)
        self.upload_notice.setWordWrap(True)
        footer.addWidget(self.upload_notice, 1)
        self.error_button = button("Подробнее", self.show_error)
        self.retry_button = button("Повторить подготовку", self.prepare)
        for control in (self.error_button, self.retry_button):
            footer.addWidget(control)
            control.hide()
        layout.addLayout(footer)
        return page

    def build_meeting(self) -> QWidget:
        page = QWidget()
        layout = column(page, (38, 34, 38, 24), 19)
        layout.addWidget(label("Встреча", "pageTitle"))
        card = QFrame()
        card.setObjectName("surface")
        outer = column(card, (24, 24, 24, 24), 0)
        outer.addStretch()
        body = QWidget()
        body.setFixedWidth(420)
        controls = column(body, (0, 0, 0, 0), 10)
        controls.addWidget(label("Запись встречи", "cardTitle"))
        intro = label("В запись попадут микрофон и весь звук выбранного устройства воспроизведения.", muted=True)
        intro.setWordWrap(True)
        intro.setMinimumHeight(38)
        controls.addWidget(intro)
        controls.addSpacing(8)
        self.mic_choice, self.output_choice = QComboBox(), QComboBox()
        self.mic_level, self.output_level = QProgressBar(), QProgressBar()
        for title, choice, meter in (
            ("Микрофон", self.mic_choice, self.mic_level),
            ("Наушники или динамики", self.output_choice, self.output_level),
        ):
            controls.addWidget(label(title, "sectionTitle"))
            choice.setAccessibleName(title)
            choice.currentIndexChanged.connect(self.update_meeting_controls)
            controls.addWidget(choice)
            meter.setTextVisible(False)
            meter.setFixedHeight(5)
            meter.setRange(0, 100)
            meter.setValue(0)
            meter.hide()
            controls.addWidget(meter)

        self.meeting_stage = label("Подготовка приложения", muted=True)
        self.meeting_stage.setWordWrap(True)
        self.meeting_stage.setMinimumHeight(20)
        self.meeting_time = label(style="recordingTime")
        self.meeting_time.hide()
        info = QHBoxLayout()
        info.addWidget(self.meeting_stage, 1)
        info.addWidget(self.meeting_time)
        controls.addSpacing(8)
        controls.addLayout(info)
        self.meeting_progress = QProgressBar()
        self.meeting_progress.setFixedHeight(6)
        self.meeting_progress.setTextVisible(False)
        self.meeting_progress.hide()
        controls.addWidget(self.meeting_progress)

        actions = QHBoxLayout()
        self.meeting_record = button("Начать запись", self.start_meeting, "primary", "microphone")
        self.meeting_record.setEnabled(False)
        self.meeting_end = button("Завершить запись", self.stop_meeting, "stop")
        self.meeting_cancel = button("Отменить обработку", self.cancel)
        self.meeting_refresh = button("Обновить устройства", self.refresh_devices)
        self.meeting_recover = button("Сохранить незавершённую запись", self.recover_meeting, "primary")
        self.meeting_details = button("Подробнее", self.show_meeting_error)
        for control in (self.meeting_record, self.meeting_end, self.meeting_cancel, self.meeting_refresh,
                        self.meeting_recover, self.meeting_details):
            actions.addWidget(control)
            if control not in (self.meeting_record, self.meeting_refresh):
                control.hide()
        actions.addStretch()
        controls.addLayout(actions)
        outer.addWidget(body, 0, CENTER)
        outer.addStretch()
        layout.addWidget(card, 1)
        return page

    def build_history(self) -> QWidget:
        page = QWidget()
        layout = column(page, (38, 34, 38, 24), 19)
        toolbar = QHBoxLayout()
        toolbar.addWidget(label("История", "pageTitle"), 1)
        self.search_input = QLineEdit()
        self.search_input.setObjectName("historySearch")
        self.search_input.setAccessibleName("Поиск по текстам стенограмм")
        self.search_input.setPlaceholderText("Поиск по стенограммам")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setMinimumWidth(240)
        self.search_input.setMaximumWidth(320)
        self.search_input.textChanged.connect(self.queue_search)
        toolbar.addWidget(self.search_input)
        layout.addLayout(toolbar)
        card = QFrame()
        card.setObjectName("surface")
        card_layout = column(card, (7, 7, 7, 7), 0)
        self.history_states = QStackedWidget()
        card_layout.addWidget(self.history_states)
        layout.addWidget(card, 1)

        self.list = QListWidget()
        self.list.setMouseTracking(True)
        self.list.setUniformItemSizes(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setItemDelegate(HistoryRow(self.list))
        self.list.itemClicked.connect(self.activate_record)
        self.list.itemActivated.connect(self.activate_record)
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self.history_menu)
        delete_key = QShortcut(QKeySequence(Qt.Key.Key_Delete), self.list)
        delete_key.setContext(Qt.ShortcutContext.WidgetShortcut)
        delete_key.activated.connect(lambda: self.delete_history_item(self.list.currentItem()))
        self.history_states.addWidget(self.list)

        empty = QWidget()
        empty_layout = column(empty, (0, 0, 0, 0), 12)
        empty_layout.addStretch()
        self.history_empty_title = label("Записей пока нет", "cardTitle")
        empty_layout.addWidget(self.history_empty_title, 0, CENTER)
        self.history_empty_action = button("Добавить видео", lambda: self.navigate(self.upload_page), "primary")
        empty_layout.addWidget(self.history_empty_action, 0, CENTER)
        empty_layout.addStretch()
        self.history_states.addWidget(empty)
        return page

    def build_detail(self) -> QWidget:
        page = QWidget()
        layout = column(page, (38, 22, 38, 24), 15)
        actions = QHBoxLayout()
        actions.addWidget(button("К истории", lambda: self.navigate(self.history_page), "back", "back"))
        actions.addStretch()
        self.play_meeting = button("Открыть аудио", self.open_meeting_audio)
        self.retry_meeting = button("Расшифровать аудио", self.retry_meeting_audio)
        self.play_meeting.hide()
        self.retry_meeting.hide()
        actions.addWidget(self.retry_meeting)
        actions.addWidget(self.play_meeting)
        self.delete_button = button("Удалить запись", self.delete_selected, "danger", "trash")
        actions.addWidget(self.delete_button)
        layout.addLayout(actions)
        head = QHBoxLayout()
        head.setSpacing(18)
        title_box = QVBoxLayout()
        title_box.setSpacing(5)
        self.record_title = label(style="pageTitle")
        self.record_title.setWordWrap(True)
        self.record_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        title_box.addWidget(self.record_title)
        self.record_date = label(style="small", muted=True)
        title_box.addWidget(self.record_date)
        head.addLayout(title_box, 1)
        self.copy_button = button("Скопировать путь к TXT", self.copy_path, glyph="copy")
        head.addWidget(self.copy_button, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(head)

        panels = QHBoxLayout()
        panels.setSpacing(16)
        reader = QFrame()
        reader.setObjectName("surface")
        reader_layout = column(reader, (21, 17, 15, 16), 13)
        reader_header = QHBoxLayout()
        reader_header.addWidget(label("Стенограмма", "sectionTitle"), 1)
        self.copy_text_button = button("Скопировать текст", self.copy_text, glyph="copy")
        self.copy_text_button.setEnabled(False)
        reader_header.addWidget(self.copy_text_button)
        reader_layout.addLayout(reader_header)
        self.transcript = QTextBrowser()
        self.transcript.setAccessibleName("Текст стенограммы")
        self.transcript.document().setDocumentMargin(0)
        reader_layout.addWidget(self.transcript, 1)
        panels.addWidget(reader, 7)

        notes = QFrame()
        notes.setObjectName("surface")
        notes.setMinimumWidth(205)
        notes.setMaximumWidth(310)
        notes_layout = column(notes, (16, 17, 16, 16), 12)
        notes_layout.addWidget(label("Личная заметка", "sectionTitle"))
        self.note = QPlainTextEdit()
        self.note.setAccessibleName("Личная заметка")
        self.note.setPlaceholderText("О чём эта запись?")
        self.note.textChanged.connect(self.note_changed)
        notes_layout.addWidget(self.note, 1)
        self.save_button = button("Сохранить заметку", self.save_note)
        notes_layout.addWidget(self.save_button, 0, LEFT)
        panels.addWidget(notes, 3)
        layout.addLayout(panels, 1)
        self.detail_notice = label(style="small", muted=True)
        self.detail_notice.setMinimumHeight(17)
        layout.addWidget(self.detail_notice)
        return page

    def navigate(self, page: QWidget) -> bool:
        if (page is not self.detail_page and self.pages.currentWidget() is self.detail_page
                and not self.save_note(quiet=True)):
            return False
        self.pages.setCurrentWidget(page)
        self.nav_upload.setChecked(page is self.upload_page)
        self.nav_history.setChecked(page in (self.history_page, self.detail_page))
        if self.nav_meeting is not None:
            self.nav_meeting.setChecked(page is self.meeting_page)
        active_page = self.meeting_page if self.operation in MEETING_JOBS else self.upload_page
        self.rail_activity.setVisible(self.task is not None and page is not active_page)
        return True

    def load_history(self) -> None:
        self.records = {record.id: record for record in self.history.list()}
        self.list.clear()
        self.queue_search()

    def render_history(self, matches: dict[str, str] | None = None) -> None:
        self.list.clear()
        for record in self.records.values():
            if matches is not None and record.id not in matches:
                continue
            preview = matches[record.id] if matches is not None else " ".join(record.note.split())
            item = QListWidgetItem(record.source_name)
            item.setData(Qt.ItemDataRole.UserRole, record.id)
            item.setData(Qt.ItemDataRole.UserRole + 1, (preview, format_date(record)))
            item.setToolTip(escape(record.source_name))
            self.list.addItem(item)
        self.history_empty_title.setText("Ничего не найдено" if matches is not None else "Записей пока нет")
        self.history_empty_action.setVisible(matches is None)
        self.history_states.setCurrentIndex(0 if self.list.count() else 1)

    def queue_search(self) -> None:
        self.search_version += 1
        if self.search_cancel is not None:
            self.search_cancel.set()
        self.search_timer.stop()
        if not search_terms(self.search_input.text()):
            self.render_history()
        elif not self.records:
            self.render_history({})
        else:
            if not self.list.count():
                self.history_empty_title.setText("Поиск по стенограммам…")
                self.history_empty_action.hide()
                self.history_states.setCurrentIndex(1)
            self.search_timer.start(180)

    def start_search(self) -> None:
        terms = search_terms(self.search_input.text())
        records = tuple(self.records.values())
        version = self.search_version
        cancelled = self.search_cancel = threading.Event()

        def run() -> None:
            matches = self.history.search(records, terms, cancelled)
            if not cancelled.is_set():
                self.events.put(("history_matches", version, matches))

        threading.Thread(target=run, daemon=True).start()

    def activate_record(self, item: QListWidgetItem) -> None:
        identifier = item.data(Qt.ItemDataRole.UserRole)
        if identifier in self.records:
            self.open_record(identifier)

    def history_menu(self, point) -> None:
        item = self.list.itemAt(point)
        if item is None:
            return
        identifier = item.data(Qt.ItemDataRole.UserRole)
        menu = QMenu(self.list)
        remove = menu.addAction("Удалить запись…")
        remove.setEnabled(not self.processing_meeting(identifier))
        if menu.exec(self.list.viewport().mapToGlobal(point)) == remove:
            self.delete_record(identifier)
        menu.deleteLater()

    def delete_history_item(self, item: QListWidgetItem | None) -> None:
        if item is not None:
            self.delete_record(item.data(Qt.ItemDataRole.UserRole))

    def delete_selected(self) -> None:
        if self.selected is not None:
            self.delete_record(self.selected)

    def processing_meeting(self, identifier: str) -> bool:
        return self.task is not None and self.meeting_saved is not None and self.meeting_saved.id == identifier

    def delete_record(self, identifier: str) -> None:
        record = self.records.get(identifier)
        if record is None or self.processing_meeting(identifier):
            return
        dialog = QMessageBox(QMessageBox.Icon.Warning, "Удаление записи", record.source_name, parent=self)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        files = "Стенограмма, аудиозапись и личная заметка" if record.audio_name else "Стенограмма и личная заметка"
        dialog.setInformativeText(f"{files} будут удалены.")
        remove = dialog.addButton("Удалить", QMessageBox.ButtonRole.DestructiveRole)
        cancel = dialog.addButton("Отмена", QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(cancel)
        dialog.setEscapeButton(cancel)
        dialog.exec()
        if dialog.clickedButton() != remove:
            return
        try:
            self.history.delete(record.id)
        except (OSError, sqlite3.Error, ValueError) as error:
            QMessageBox.warning(self, "Не удалось удалить запись", str(error))
            return
        if self.selected == record.id:
            self.selected = None
            self.transcript_text = ""
        self.load_history()
        self.navigate(self.history_page)

    def open_record(self, identifier: str) -> None:
        if (self.pages.currentWidget() is self.detail_page
                and (self.selected == identifier or not self.save_note(quiet=True))):
            return
        record = self.records[identifier]
        self.selected = record.id
        self.record_title.setText(record.source_name)
        self.record_date.setText(format_date(record))
        self.record_date.setVisible(not record.audio_name)
        self.detail_notice.clear()
        self.display_transcript(record)
        self.note.setPlainText(record.note)
        self.note_changed()
        self.navigate(self.detail_page)
        self.transcript.setFocus(Qt.FocusReason.OtherFocusReason)

    def display_transcript(self, record: Recording) -> None:
        processing = self.processing_meeting(record.id)
        self.delete_button.setEnabled(not processing)
        self.delete_button.setToolTip("Сначала завершите или отмените обработку встречи." if processing else "")
        path = self.history.transcripts / record.transcript_name
        have_audio = bool(record.audio_name) and (self.history.audio / record.audio_name).is_file()
        self.play_meeting.setVisible(have_audio)
        self.retry_meeting.setVisible(
            have_audio and not processing and not path.is_file() and self.meeting_page is not None
        )
        self.retry_meeting.setEnabled(self.ready and self.task is None)
        try:
            self.transcript_text = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            self.transcript_text = ""
            if processing:
                self.transcript.setPlainText("Идёт распознавание. Текст появится здесь автоматически.")
            elif have_audio and not path.exists():
                self.transcript.setPlainText("Стенограмма ещё не сформирована.")
            else:
                self.transcript.setPlainText("Не удалось открыть TXT. Проверьте папку стенограмм.")
            self.copy_button.setEnabled(False)
        else:
            self.transcript.setHtml(transcript_html(self.transcript_text))
            self.copy_button.setEnabled(True)
        self.copy_text_button.setEnabled(bool(self.transcript_text))

    def note_changed(self) -> None:
        if self.selected is not None:
            self.save_button.setEnabled(self.note.toPlainText() != self.records[self.selected].note)

    def save_note(self, quiet: bool = False) -> bool:
        if self.selected is None or self.pages.currentWidget() is not self.detail_page:
            return True
        record = self.records[self.selected]
        note = self.note.toPlainText()
        if note == record.note:
            return True
        try:
            self.history.save_note(record.id, note)
        except sqlite3.Error as error:
            QMessageBox.warning(self, "Не удалось сохранить заметку", str(error))
            return False
        self.load_history()
        self.note_changed()
        if not quiet:
            self.detail_notice.setText("Заметка сохранена")
        return True

    def copy_path(self) -> None:
        if self.selected is None:
            return
        path = self.history.transcripts / self.records[self.selected].transcript_name
        if not path.is_file():
            QMessageBox.warning(self, "Файл не найден", str(path))
            return
        QApplication.clipboard().setText(str(path))
        self.detail_notice.setText("Путь к TXT скопирован")

    def copy_text(self) -> None:
        if self.transcript_text:
            QApplication.clipboard().setText(self.transcript_text)
            self.detail_notice.setText("Текст стенограммы скопирован")

    def open_folder(self) -> None:
        try:
            self.history.transcripts.mkdir(exist_ok=True)
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.history.transcripts))):
                raise OSError("Не удалось открыть папку в Проводнике.")
        except OSError as error:
            QMessageBox.warning(self, "Папка стенограмм", str(error))

    def open_meeting(self) -> None:
        if self.navigate(self.meeting_page):
            self.ensure_devices()

    def ensure_devices(self) -> None:
        if self.pages.currentWidget() is not self.meeting_page or not self.ready or self.task is not None:
            return
        if self.runtime.has_pending_meeting():
            self.meeting_stage.setText("Найдена незавершённая запись встречи")
        elif not self.devices_requested:
            self.refresh_devices()

    def update_meeting_controls(self) -> None:
        if self.meeting_page is None:
            return
        idle = self.task is None
        pending = idle and self.ready and self.runtime.has_pending_meeting()
        can_select = idle and self.ready and not pending
        self.mic_choice.setEnabled(can_select)
        self.output_choice.setEnabled(can_select)
        self.meeting_refresh.setEnabled(can_select)
        self.meeting_refresh.setVisible(idle and not pending)
        self.meeting_recover.setVisible(pending)
        self.meeting_record.setVisible(idle and not pending)
        self.meeting_record.setEnabled(
            can_select and self.mic_choice.currentData() is not None and self.output_choice.currentData() is not None
        )
        self.meeting_end.setVisible(self.operation == "meeting" and self.meeting_stop is not None
                                    and not self.meeting_stop.is_set())
        self.meeting_cancel.setVisible(self.operation in {"meeting_recover", "meeting_retry"}
                                       or (self.operation == "meeting" and self.meeting_saved is not None))
        self.retry_meeting.setEnabled(idle and self.ready)

    def refresh_devices(self) -> None:
        if self.task is None and self.ready:
            self.devices_requested = True
            self.start("meeting_devices", lambda task, _: self.runtime.meeting_devices(task))

    def fill_devices(self, devices: dict) -> None:
        for choice, items, default in (
            (self.mic_choice, devices["microphones"], devices["default_microphone"]),
            (self.output_choice, devices["outputs"], devices["default_output"]),
        ):
            previous = choice.currentData()
            choice.blockSignals(True)
            choice.clear()
            for identifier, name in items:
                choice.addItem(name, identifier)
            candidate = choice.findData(previous)
            choice.setCurrentIndex(candidate if candidate >= 0 else max(0, choice.findData(default)))
            choice.blockSignals(False)

    def start_meeting(self) -> None:
        if self.task is not None or not self.ready:
            return
        microphone, speaker = self.mic_choice.currentData(), self.output_choice.currentData()
        if microphone is None or speaker is None:
            return
        stop = self.meeting_stop = threading.Event()
        self.start("meeting", lambda task, progress: self.runtime.record_meeting(
            microphone, speaker, self.history, task, stop, progress,
            lambda data: self.events.put(("meeting_capture", data)),
            lambda record: self.events.put(("meeting_audio", record)),
        ))

    def stop_meeting(self) -> None:
        if self.operation == "meeting" and self.meeting_stop is not None:
            self.meeting_stop.set()
            self.show_progress("Завершение записи", None)

    def recover_meeting(self) -> None:
        if self.task is None and self.ready:
            self.start("meeting_recover", lambda task, progress: self.runtime.save_pending_meeting(
                self.history, task, progress, lambda record: self.events.put(("meeting_audio", record)),
            ))

    def open_meeting_audio(self) -> None:
        record = self.records.get(self.selected)
        if record is not None:
            path = self.history.audio / record.audio_name
            if not path.is_file() or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
                QMessageBox.warning(self, "Аудиозапись", "Не удалось открыть аудиофайл.")

    def retry_meeting_audio(self) -> None:
        record = self.records.get(self.selected)
        if record is not None and self.ready and self.task is None and self.navigate(self.meeting_page):
            self.start("meeting_retry", lambda task, progress: self.runtime.transcribe_meeting(
                record, self.history, task, progress,
            ))
            self.meeting_saved = record

    def show_meeting_error(self) -> None:
        dialog = QMessageBox(QMessageBox.Icon.Warning, "Встреча", self.meeting_stage.text(), parent=self)
        dialog.setDetailedText(self.meeting_error[-3000:])
        dialog.exec()

    def choose_file(self) -> None:
        if not self.ready or self.task is not None:
            return
        filename, _ = QFileDialog.getOpenFileName(
            self, "Выберите видео", "",
            "Видео (*.mp4 *.mov *.mkv *.avi *.webm *.m4v *.wmv *.mpeg *.mpg *.ts *.m2ts *.3gp *.flv);;Все файлы (*)",
        )
        if filename:
            self.start_video(Path(filename))

    def start_video(self, path: Path) -> bool:
        if not self.ready or self.task is not None:
            return False
        if not path.is_file():
            QMessageBox.warning(self, "Выбор видео", "Выберите видеофайл.")
            return False
        if not self.navigate(self.upload_page):
            return False
        self.start("video", lambda task, progress: self.runtime.transcribe(path, self.history, task, progress), path.name)
        return True

    def prepare(self) -> None:
        if self.task is None:
            self.start("prepare", self.runtime.prepare)

    def start(self, operation, work, filename: str = "") -> None:
        task = self.task = Task()
        self.operation = operation
        self.choose_button.setEnabled(False)
        self.drop.setAcceptDrops(False)
        self.cancel_button.setEnabled(True)
        if operation in MEETING_JOBS:
            self.meeting_saved = None
            self.meeting_details.hide()
            self.meeting_cancel.setEnabled(True)
            self.rail_activity.setVisible(self.pages.currentWidget() is not self.meeting_page)
            status = {
                "meeting_devices": "Поиск устройств",
                "meeting": "Подключение устройств",
                "meeting_recover": "Восстановление аудиозаписи",
                "meeting_retry": "Подготовка аудиозаписи",
            }[operation]
            self.show_progress(status, None)
        else:
            self.error_button.hide()
            self.retry_button.hide()
            self.upload_notice.clear()
            heading = "Подготовка приложения" if operation == "prepare" else "Расшифровка видео"
            self.job_title.setText(heading)
            self.job_filename.setText(filename)
            self.job_filename.setVisible(bool(filename))
            self.rail_activity.setText(heading)
            self.rail_activity.setVisible(self.pages.currentWidget() is not self.upload_page)
            self.upload_states.setCurrentIndex(1)
            self.show_progress("Инициализация" if operation == "prepare" else "Открытие видео", None)
        self.update_meeting_controls()

        def progress(stage: str, amount: float | None) -> None:
            self.events.put(("progress", stage, amount))

        def run() -> None:
            try:
                result = work(task, progress)
            except Cancelled:
                self.events.put(("cancelled", operation))
            except Exception as error:
                if operation == "prepare":
                    try:
                        self.runtime.setup_error.write_text(str(error), encoding="utf-8")
                    except OSError:
                        pass
                self.events.put(("error", operation, str(error)))
            else:
                self.events.put(("done", operation, result))

        threading.Thread(target=run, daemon=True).start()

    def show_progress(self, stage: str, amount: float | None) -> None:
        if self.operation in MEETING_JOBS:
            if self.meeting_stop is not None and self.meeting_stop.is_set():
                self.hide_capture()
                self.update_meeting_controls()
            self.rail_activity.setText(stage)
            self.meeting_stage.setText(stage)
            self.meeting_progress.show()
            meter = self.meeting_progress
        else:
            self.job_stage.setText(stage)
            self.job_percent.setText("" if amount is None else f"{int(amount)}%")
            meter = self.progress
        if amount is None:
            meter.setRange(0, 0)
        else:
            meter.setRange(0, 100)
            meter.setValue(max(0, min(100, int(amount))))

    def poll(self) -> None:
        if self.meeting_started is not None and self.meeting_stop is not None and not self.meeting_stop.is_set():
            elapsed = int(time.monotonic() - self.meeting_started)
            hours, remainder = divmod(elapsed, 3600)
            minutes, seconds = divmod(remainder, 60)
            time_label = f"{hours:02}:{minutes:02}:{seconds:02}"
            if self.meeting_time.text() != time_label:
                self.meeting_time.setText(time_label)
                self.rail_activity.setText(f"Идёт запись · {time_label}")
        while True:
            try:
                event, *data = self.events.get_nowait()
            except queue.Empty:
                return
            if event == "progress":
                if self.task is not None and not self.task.cancelled.is_set():
                    self.show_progress(*data)
                continue
            if event == "history_matches":
                version, matches = data
                if version == self.search_version and not self.closing:
                    self.render_history(matches)
                continue
            if event == "meeting_capture":
                capture, = data
                if self.meeting_stop is not None and not self.meeting_stop.is_set():
                    if capture.get("recording"):
                        self.meeting_started = time.monotonic()
                        self.meeting_progress.hide()
                        self.meeting_stage.setText("Идёт запись")
                        self.meeting_time.show()
                        self.mic_level.show()
                        self.output_level.show()
                    if "levels" in capture:
                        self.mic_level.setValue(capture["levels"][0])
                        self.output_level.setValue(capture["levels"][1])
                continue
            if event == "meeting_audio":
                self.meeting_saved, = data
                self.load_history()
                self.update_meeting_controls()
                continue
            if self.closing:
                self.task = None
                self.close()
                return
            self.finish(event, *data)

    def finish(self, event: str, operation: str, result=None) -> None:
        self.task = None
        self.operation = ""
        self.rail_activity.hide()
        if operation in MEETING_JOBS:
            self.finish_meeting(event, operation, result)
            self.choose_button.setEnabled(self.ready)
            self.drop.setAcceptDrops(self.ready)
            self.update_meeting_controls()
            return
        self.upload_states.setCurrentIndex(0)
        if event == "error":
            self.error = str(result)
            self.error_button.show()
            notice = "Не удалось подготовить приложение" if operation == "prepare" else "Не удалось обработать видео"
        elif event == "cancelled":
            notice = "Операция отменена"
        elif operation == "prepare":
            self.ready = True
            notice = "Распознавание выполняется на этом компьютере."
        elif isinstance(result, Recording):
            self.load_history()
            notice = "Стенограмма сохранена"
            if self.pages.currentWidget() is self.upload_page:
                self.open_record(result.id)
        else:
            notice = "Речь в видео не обнаружена"
        self.upload_notice.setText(notice)
        self.choose_button.setEnabled(self.ready)
        self.drop.setAcceptDrops(self.ready)
        self.retry_button.setVisible(not self.ready)
        self.update_meeting_controls()
        if self.meeting_page is not None and operation == "prepare":
            self.meeting_stage.setText("Выберите устройства для записи" if self.ready else "Сначала подготовьте приложение")
        self.ensure_devices()

    def hide_capture(self) -> None:
        self.meeting_stop = None
        self.meeting_started = None
        self.meeting_time.clear()
        for widget in (self.meeting_time, self.mic_level, self.output_level):
            widget.hide()
        self.mic_level.setValue(0)
        self.output_level.setValue(0)

    def finish_meeting(self, event: str, operation: str, result) -> None:
        self.hide_capture()
        self.meeting_progress.hide()
        if event == "error":
            self.meeting_error = str(result)
            self.meeting_details.show()
            if operation == "meeting_devices":
                notice = "Не удалось получить список звуковых устройств"
            elif self.meeting_saved is not None:
                notice = "Аудио сохранено в истории. Не удалось сформировать стенограмму."
            elif self.runtime.has_pending_meeting():
                notice = "Не удалось обработать запись. Её можно сохранить повторно."
            else:
                notice = "Не удалось записать встречу"
        elif event == "cancelled":
            notice = "Аудиозапись сохранена в истории" if self.meeting_saved else "Операция отменена"
        elif operation == "meeting_devices":
            self.fill_devices(result)
            notice = "Готово к записи" if result["microphones"] and result["outputs"] else (
                "Подключите микрофон и устройство воспроизведения"
            )
        elif isinstance(result, MeetingResult):
            self.load_history()
            found = (self.history.transcripts / result.record.transcript_name).is_file()
            notice = "Аудиозапись и стенограмма сохранены" if found else "Аудиозапись сохранена. Речь не обнаружена."
            if result.warning:
                self.meeting_error = result.warning
                self.meeting_details.show()
                notice = "Встреча сохранена частично"
        else:
            notice = "Запись не содержит аудио"
        if isinstance(result, MeetingResult) and self.pages.currentWidget() is self.meeting_page:
            self.open_record(result.record.id)
            self.detail_notice.setText(notice)
        elif (self.meeting_saved is not None and self.selected == self.meeting_saved.id
                and self.pages.currentWidget() is self.detail_page):
            # The user can edit the note while speech recognition runs.
            self.display_transcript(self.meeting_saved)
            self.detail_notice.setText(notice)
        self.meeting_saved = None
        self.meeting_stage.setText(notice)

    def show_error(self) -> None:
        dialog = QMessageBox(QMessageBox.Icon.Warning, "Dictator", self.upload_notice.text(), parent=self)
        dialog.setDetailedText(self.error[-3000:])
        dialog.exec()

    def cancel(self) -> None:
        if self.task is not None:
            self.cancel_button.setEnabled(False)
            if self.operation in MEETING_JOBS:
                self.meeting_cancel.setEnabled(False)
            self.show_progress("Отмена…", None)
            self.task.cancel()

    def closeEvent(self, event):
        if not self.save_note(quiet=True):
            event.ignore()
        elif self.task is None:
            if self.search_cancel is not None:
                self.search_cancel.set()
            event.accept()
        else:
            event.ignore()
            if self.operation == "meeting" and self.meeting_saved is None:
                if self.meeting_stop is not None and not self.meeting_stop.is_set() and QMessageBox.question(
                    self, "Встреча", "Завершить текущую запись и сохранить аудио?",
                ) == QMessageBox.StandardButton.Yes:
                    self.stop_meeting()
                return
            if not self.closing and QMessageBox.question(
                self, "Выход", "Прервать текущую операцию и закрыть Dictator?",
            ) == QMessageBox.StandardButton.Yes:
                # The worker may finish while the confirmation dialog runs its event loop.
                if self.task is None:
                    event.accept()
                else:
                    self.closing = True
                    self.cancel()


def main() -> None:
    app = QApplication(sys.argv)
    app.setApplicationName("Dictator")
    app.setStyle("Fusion")
    default_dir = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation)
    data_dir = Path(os.environ.get("DICTATOR_DATA_DIR") or default_dir)
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        lock = QLockFile(str(data_dir / "dictator.lock"))
        lock.setStaleLockTime(0)
        if not lock.tryLock(0):
            QMessageBox.information(None, "Dictator", "Папка данных уже используется или недоступна.")
            return
        try:
            window = DictatorWindow(data_dir)
            window.show()
            app.exec()
        finally:
            lock.unlock()
    except (OSError, sqlite3.Error) as error:
        QMessageBox.critical(None, "Не удалось запустить Dictator", str(error))
