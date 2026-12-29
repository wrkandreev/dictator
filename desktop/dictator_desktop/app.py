import os
import queue
import sqlite3
import sys
import threading
from datetime import datetime
from html import escape
from pathlib import Path

from PySide6.QtCore import QEvent, QLockFile, QSettings, QSize, QStandardPaths, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFrame, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QListWidgetItem,
    QMainWindow, QMenu, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
    QScrollArea, QSizePolicy, QStackedWidget, QSystemTrayIcon, QTextBrowser, QVBoxLayout, QWidget,
)

from dictator_desktop import APP_ID, VERSION
from dictator_desktop.glossary import (
    AGENT_PROMPT, GLOSSARY_FILENAME, GlossaryFormatError, glossary_summary,
    import_glossary,
)
from dictator_desktop.directory_ui import DirectoryControls
from dictator_desktop.history import History, Recording, flac_duration, search_terms
from dictator_desktop.personal_glossary import PersonalGlossary
from dictator_desktop.personal_ui import PersonalGlossaryControls
from dictator_desktop.runtime import Cancelled, MediaError, MeetingResult, Runtime, Task
from dictator_desktop.transcript_edit import correct_selection
from dictator_desktop.ui import ACCENT, INK, MEDIA_FILTERS, STYLE, DropArea, HistoryRow, application_icon, apply_theme, icon
from dictator_desktop.ui import preference_section, preferences_page, tray_icon
from dictator_desktop.voice_ui import VoiceControls
from dictator_desktop.voice_library import VoiceLibrary
from dictator_desktop.voice_sync import VoiceSync
from dictator_desktop.team_client import TeamClient
from dictator_desktop.team_ui import TeamControls


CENTER = Qt.AlignmentFlag.AlignHCenter
LEFT = Qt.AlignmentFlag.AlignLeft
MEETING_JOBS = {"meeting", "meeting_recover", "meeting_retry"}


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
        color = {"nav": "#e0ece4", "danger": "#943d36", "primary": "#ffffff", "stop": "#ffffff"}.get(style, ACCENT)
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


def duration_text(seconds: float) -> str:
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}"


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
        parts.append(
            f'<p style="margin-top: 0; margin-bottom: 16px; line-height: 145%; white-space: pre-wrap">{paragraph}</p>'
        )
    return f'<body style="color: {INK}; font-family: Segoe UI; font-size: 15px">{"".join(parts)}</body>'


class DictatorWindow(QMainWindow, VoiceControls, TeamControls, VoiceLibrary, DirectoryControls, PersonalGlossaryControls):
    def __init__(self, data_dir: Path):
        super().__init__()
        self.history = History(data_dir)
        self.runtime = Runtime(data_dir)
        self.glossary_path = data_dir / GLOSSARY_FILENAME
        self.personal_glossary = PersonalGlossary(data_dir)
        self.team = TeamClient(data_dir, self)
        self.voice_sync = VoiceSync(self.team, self.history, self)
        self.events = queue.Queue()
        self.task: Task | None = None
        self.operation = ""
        self.ready = False
        self.closing = False
        self.exit_after_meeting = False
        self.tray = None
        self.capture_available = sys.platform in {"linux", "win32", "darwin"}
        self.error = ""
        self.records: dict[str, Recording] = {}
        self.selected: str | None = None
        self.transcript_text = ""
        self.voice_document = self.voice_undo = self.voice_player = self.playing = None
        self.voice_matches = {}
        self.search_version = 0
        self.search_cancel: threading.Event | None = None
        self.meeting_stop: threading.Event | None = None
        self.paused = False
        self.meeting_saved: Recording | None = None
        self.settings = QSettings(str(data_dir / "settings.ini"), QSettings.Format.IniFormat)
        self.device_task: Task | None = None
        self.durations: dict[str, str] = {}
        self.transcribed: set[str] = set()

        self.setWindowTitle("Dictator")
        self.setWindowIcon(application_icon())
        self.resize(1152, 754)
        self.setMinimumSize(840, 590)
        font = QFont("Segoe UI")
        font.setPixelSize(14)
        self.setFont(font)
        self.setStyleSheet(STYLE)
        self.build()
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.build_tray()
        self.update_voice_options()
        self.team.changed.connect(self.refresh_team)
        self.team.changed.connect(self.refresh_visible_voices)
        self.team.changed.connect(self.refresh_visible_directory)
        self.voice_sync.changed.connect(self.refresh_visible_voices)
        self.team.revoked.connect(self.clear_team_matches)
        self.refresh_team()
        QTimer.singleShot(0, self.team.startup)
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
        self.settings_page = self.build_settings()
        self.history_page = self.build_history()
        self.voices_page = self.build_voices()
        self.glossary_page = self.build_glossary()
        self.directory_page = self.build_directory()
        self.detail_page = self.build_detail()
        self.team_page = self.build_team()
        for page in (self.upload_page, self.settings_page, self.history_page, self.voices_page, self.glossary_page,
                     self.directory_page, self.detail_page, self.team_page):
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
        self.nav_settings = button("Настройки", lambda: self.navigate(self.settings_page), "nav", "settings")
        self.nav_settings.setCheckable(True)
        self.nav_history = button("История", lambda: self.navigate(self.history_page), "nav", "history")
        self.nav_voices = button("Голоса", lambda: self.navigate(self.voices_page), "nav", "microphone")
        self.nav_glossary = button("Словарь", lambda: self.navigate(self.glossary_page), "nav", "book")
        self.nav_directory = button("Справочник", lambda: self.navigate(self.directory_page), "nav", "folder")
        self.nav_team = button("Команда", lambda: self.navigate(self.team_page), "nav", "people")
        for item in (self.nav_upload, self.nav_history, self.nav_voices, self.nav_directory, self.nav_glossary, self.nav_team):
            item.setCheckable(True)
            layout.addWidget(item)
        self.team_notice = button("Обновления Тензум", lambda: self.navigate(self.team_page), "nav")
        self.team_notice.hide()
        layout.addWidget(self.team_notice)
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
        layout.addWidget(self.nav_settings)
        return rail

    def build_upload(self) -> QWidget:
        page = QWidget()
        layout = column(page, (38, 34, 38, 24), 19)
        layout.addWidget(label("Новая запись", "pageTitle"))
        self.upload_states = QStackedWidget()
        layout.addWidget(self.upload_states, 1)
        idle = QWidget()
        choices = QHBoxLayout(idle)
        choices.setContentsMargins(0, 0, 0, 0)
        choices.setSpacing(18)
        self.drop = DropArea()
        self.drop.file_dropped.connect(lambda path: self.start_media(Path(path)))
        choices.addWidget(self.drop, 1)
        idle_layout = column(self.drop, (12, 20, 12, 20), 0)
        idle_layout.addStretch()
        self.choose_button = button("", self.choose_file, "filePicker")
        self.choose_button.setAccessibleName("Выбрать аудио или видео")
        self.choose_button.setFixedSize(112, 112)
        self.choose_button.setIcon(icon("upload", "#ffffff"))
        self.choose_button.setIconSize(QSize(38, 38))
        self.choose_button.setEnabled(False)
        idle_layout.addWidget(self.choose_button, 0, CENTER)
        idle_layout.addSpacing(19)
        idle_layout.addWidget(label("Аудио или видео", "cardTitle"), 0, CENTER)
        idle_layout.addSpacing(6)
        hint = label("Выберите файл или перетащите его сюда", "small", True)
        hint.setWordWrap(True)
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        idle_layout.addWidget(hint)
        self.drop.clicked.connect(self.choose_file)
        self.drop.setCursor(Qt.CursorShape.PointingHandCursor)
        idle_layout.addStretch()
        if self.capture_available:
            record = QFrame()
            record.setObjectName("surface")
            choices.addWidget(record, 1)
            live = column(record, (12, 20, 12, 20), 0)
            live.addStretch()
            self.meeting_record = button("REC", self.start_meeting, "record")
            self.meeting_record.setAccessibleName("Начать запись встречи")
            self.meeting_record.setFixedSize(112, 112)
            self.meeting_record.setEnabled(False)
            live.addWidget(self.meeting_record, 0, CENTER)
            live.addSpacing(19)
            self.record_heading = label("Записать встречу", "cardTitle")
            live.addWidget(self.record_heading, 0, CENTER)
            live.addSpacing(6)
            self.record_hint = label("Микрофон и звук компьютера", "small", True)
            self.record_hint.setWordWrap(True)
            self.record_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
            live.addWidget(self.record_hint)
            settings = button("Настройки звука и голосов", lambda: self.navigate(self.settings_page), "back")
            live.addWidget(settings, 0, CENTER)
            self.meeting_recover = button("Сохранить запись", self.recover_meeting, "primary")
            self.meeting_recover.hide()
            live.addWidget(self.meeting_recover, 0, CENTER)
            live.addStretch()
        self.upload_states.addWidget(idle)

        busy = QFrame()
        busy.setObjectName("surface")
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
        if self.capture_available:
            self.capture_page = self.build_capture()
            self.upload_states.addWidget(self.capture_page)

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

    def build_capture(self) -> QWidget:
        page = QFrame()
        page.setObjectName("surface")
        outer = column(page, (20, 20, 20, 20), 0)
        outer.addStretch()
        self.capture_status = label("Идёт запись", "liveStatus")
        outer.addWidget(self.capture_status, 0, CENTER)
        self.meeting_time = label("00:00:00", "recordingTime")
        outer.addWidget(self.meeting_time, 0, CENTER)
        outer.addSpacing(24)
        self.mic_level, self.output_level = QProgressBar(), QProgressBar()
        for title, meter in (("Микрофон", self.mic_level), ("Системный звук", self.output_level)):
            line = QWidget()
            line.setFixedWidth(360)
            row = QHBoxLayout(line)
            row.setContentsMargins(0, 5, 0, 5)
            row.addWidget(label(title, "small", True))
            meter.setAccessibleName(title)
            meter.setTextVisible(False)
            meter.setFixedSize(222, 6)
            meter.setRange(0, 100)
            meter.setValue(0)
            row.addWidget(meter)
            outer.addWidget(line, 0, CENTER)
        outer.addSpacing(35)
        actions = QHBoxLayout()
        actions.setSpacing(14)
        self.meeting_pause = button("Пауза", self.toggle_pause, glyph="pause")
        self.meeting_end = button("Стоп", self.stop_meeting, "stop", "stop")
        actions.addStretch()
        for control in (self.meeting_pause, self.meeting_end):
            control.setFixedSize(160, 48)
            actions.addWidget(control)
        actions.addStretch()
        outer.addLayout(actions)
        outer.addStretch()
        return page

    def build_settings(self) -> QWidget:
        page, layout = preferences_page("Настройки")

        def choice_row(box, title, choice):
            row = QHBoxLayout()
            caption = label(title)
            caption.setMinimumWidth(146)
            caption.setBuddy(choice)
            choice.setAccessibleName(title)
            choice.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            row.addWidget(caption)
            row.addWidget(choice, 1)
            box.addLayout(row)
            return row

        if self.capture_available:
            self.meeting_refresh = button("Обновить список", self.refresh_devices, "back", "sync")
            self.meeting_refresh.setEnabled(False)
            _, audio = preference_section(layout, "Звук встречи", "microphone", self.meeting_refresh)
            self.mic_choice, self.output_choice = QComboBox(), QComboBox()
            output_title = "Системный звук" if sys.platform == "darwin" else "Динамики / наушники"
            for title, choice in (("Микрофон", self.mic_choice), (output_title, self.output_choice)):
                choice.setPlaceholderText("Выберите устройство")
                choice.setEnabled(False)
                choice.currentIndexChanged.connect(self.save_devices)
                choice_row(audio, title, choice)
            self.device_status = label("Поиск устройств…", "small", True)
            self.device_status.setWordWrap(True)
            audio.addWidget(self.device_status)
            if sys.platform == "darwin":
                explanation = ("Можно записать оба источника или один из них. Для звука Mac нужна macOS 14.2 или новее. "
                               "При первом запуске записи разрешите доступ к выбранным источникам. "
                               "В запись попадают и уведомления. Предупредите участников.")
            else:
                explanation = "Записывается и микрофон, и весь звук выбранного выхода. Предупредите участников."
            hint = label(explanation, "small", True)
            hint.setWordWrap(True)
            audio.addWidget(hint)

        self.manage_voices_button = button("Открыть голоса", lambda: self.navigate(self.voices_page), "back", "next")
        _, voices = preference_section(layout, "Распознавание голосов", "brand", self.manage_voices_button)
        self.voice_toggle = QCheckBox("Разделять речь по участникам")
        self.voice_toggle.setChecked(self.settings.value("voices/enabled", False, type=bool))
        voices.addWidget(self.voice_toggle)
        self.voice_mode = QComboBox(page)
        for title, key in (("Подписывать как «Микрофон»", "mic"), ("Говорю только я", "self"),
                           ("Разделять голоса в переговорной", "room")):
            self.voice_mode.addItem(title, key)
        self.voice_mode.setCurrentIndex(max(0, self.voice_mode.findData(self.settings.value("voices/mic", "mic"))))
        if self.capture_available:
            choice_row(voices, "У микрофона", self.voice_mode)
        else:
            self.voice_mode.hide()
        self.voice_profiles_toggle = QCheckBox("Предлагать знакомые имена")
        self.voice_profiles_toggle.setChecked(self.settings.value("voices/profiles", False, type=bool))
        voices.addWidget(self.voice_profiles_toggle)
        voice_hint = label(
            "При первом разделении голосов загрузится модель (109 МБ), при сохранении образца — ещё 42 МБ.",
            "small", True,
        )
        voice_hint.setWordWrap(True)
        voices.addWidget(voice_hint)
        self.voice_toggle.toggled.connect(self.update_voice_options)
        self.voice_mode.currentIndexChanged.connect(self.update_voice_options)
        self.voice_profiles_toggle.toggled.connect(self.update_voice_options)

        _, appearance = preference_section(layout, "Оформление", "display")
        self.tray_choice = QComboBox()
        for title, value in (("Белый", "white"), ("Тёмный", "dark"), ("Значок приложения", "app")):
            self.tray_choice.addItem(title, value)
        self.tray_choice.setCurrentIndex(max(0, self.tray_choice.findData(self.settings.value("appearance/tray", "white"))))
        title = "Значок в трее" if sys.platform != "darwin" else "Значок в строке меню"
        tray_row = choice_row(appearance, title, self.tray_choice)
        self.tray_preview = label()
        self.tray_preview.setFixedSize(38, 34)
        self.tray_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        tray_row.addWidget(self.tray_preview)
        self.tray_choice.currentIndexChanged.connect(self.refresh_tray_icon)
        self.refresh_tray_icon()
        layout.addStretch()
        return page

    def refresh_tray_icon(self):
        variant = self.tray_choice.currentData()
        self.settings.setValue("appearance/tray", variant)
        glyph = tray_icon(variant)
        background = "#eef3ef" if variant == "dark" else "#202624"
        self.tray_preview.setStyleSheet(f"background: {background}; border-radius: 7px;")
        self.tray_preview.setPixmap(glyph.pixmap(22))
        if self.tray is not None:
            self.tray.setIcon(glyph)

    def build_glossary(self) -> QWidget:
        page = QWidget()
        outer = column(page, (0, 0, 0, 0), 0)
        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        outer.addWidget(scroll)
        body = QWidget()
        scroll.setWidget(body)
        layout = column(body, (38, 34, 38, 24), 19)
        layout.addWidget(label("Словарь", "pageTitle"))

        card = QFrame()
        card.setObjectName("surface")
        dictionaries = column(card, (22, 14, 22, 14), 11)
        personal_row = QHBoxLayout()
        summary = QVBoxLayout()
        summary.setSpacing(4)
        summary.addWidget(label("Личный словарь", "sectionTitle"))
        self.personal_glossary_status = label(style="small", muted=True)
        self.personal_glossary_status.setWordWrap(True)
        summary.addWidget(self.personal_glossary_status)
        personal_row.addLayout(summary, 1)
        self.personal_glossary_enabled = QCheckBox("Использовать")
        self.personal_glossary_enabled.setAccessibleName("Использовать личный словарь")
        personal_row.addWidget(self.personal_glossary_enabled)
        self.personal_glossary_open = button("Исправления и экспорт", self.open_personal_glossary)
        personal_row.addWidget(self.personal_glossary_open)
        dictionaries.addLayout(personal_row)
        self.refresh_personal_glossary()
        divider = QFrame()
        divider.setObjectName("dictionaryDivider")
        divider.setFixedHeight(1)
        dictionaries.addWidget(divider)
        default_row = QHBoxLayout()
        default_info = QWidget()
        default_summary = column(default_info, (0, 0, 0, 0), 4)
        default_summary.addWidget(label("IT-термины", "sectionTitle"))
        self.default_glossary_status = label(style="small", muted=True)
        self.default_glossary_status.setWordWrap(True)
        default_summary.addWidget(self.default_glossary_status)
        default_row.addWidget(default_info, 1)
        self.default_glossary_enabled = QCheckBox("Использовать")
        self.default_glossary_enabled.setAccessibleName("Использовать IT-словарь")
        default_row.addWidget(self.default_glossary_enabled)
        self.default_glossary_terms = button("Термины", self.choose_default_terms)
        default_row.addWidget(self.default_glossary_terms)
        dictionaries.addLayout(default_row)
        divider = QFrame()
        divider.setObjectName("dictionaryDivider")
        divider.setFixedHeight(1)
        dictionaries.addWidget(divider)

        team_row = QHBoxLayout()
        team_row.addWidget(label("Словари команды", "sectionTitle"), 1)
        team_row.addWidget(button("Команда", lambda: self.navigate(self.team_page)))
        dictionaries.addLayout(team_row)
        self.team_glossary_status = label(style="small", muted=True)
        dictionaries.addWidget(self.team_glossary_status)
        self.team_glossary_rows = QScrollArea()
        self.team_glossary_rows.setFrameShape(QFrame.Shape.NoFrame)
        self.team_glossary_rows.setWidgetResizable(True)
        self.team_glossary_rows.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.team_glossary_rows.hide()
        self.team_glossary_rows_key = None
        dictionaries.addWidget(self.team_glossary_rows)
        divider = QFrame()
        divider.setObjectName("dictionaryDivider")
        divider.setFixedHeight(1)
        dictionaries.addWidget(divider)

        custom_header = QHBoxLayout()
        self.glossary_name = label(style="sectionTitle")
        self.glossary_name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        custom_header.addWidget(self.glossary_name, 1)
        self.custom_glossary_enabled = QCheckBox("Использовать")
        self.custom_glossary_enabled.setAccessibleName("Использовать загруженный словарь")
        custom_header.addWidget(self.custom_glossary_enabled)
        dictionaries.addLayout(custom_header)

        row = QHBoxLayout()
        row.setSpacing(10)
        self.glossary_status = label(style="small", muted=True)
        self.glossary_status.setWordWrap(True)
        row.addWidget(self.glossary_status, 1)
        self.glossary_load = button("Загрузить JSON", self.choose_glossary, "primary", "upload")
        self.glossary_delete = button("Удалить", self.delete_glossary, "danger", "trash")
        row.addWidget(self.glossary_load)
        row.addWidget(self.glossary_delete)
        dictionaries.addLayout(row)
        layout.addWidget(card)

        for checkbox, key in (
            (self.personal_glossary_enabled, "glossary/personalEnabled"),
            (self.default_glossary_enabled, "glossary/defaultEnabled"),
            (self.custom_glossary_enabled, "glossary/customEnabled"),
        ):
            checkbox.setChecked(self.settings.value(key, True, type=bool))
            checkbox.toggled.connect(lambda enabled, setting=key: self.set_glossary_enabled(setting, enabled))

        guide = QFrame()
        guide.setObjectName("surface")
        instructions = column(guide, (22, 16, 22, 16), 10)
        instructions.addWidget(label("Как подготовить словарь", "sectionTitle"))
        for step in (
            "1. Вставьте промпт в чат с агентом, у которого есть доступ к вашей Wiki.",
            "2. Подставьте ссылку на нужный раздел и попросите агента собрать JSON.",
            "3. Скачайте JSON или сохраните ответ агента в файл .json. Загрузите файл здесь.",
        ):
            line = label(step, muted=True)
            line.setWordWrap(True)
            instructions.addWidget(line)
        prompt_header = QHBoxLayout()
        prompt_header.addWidget(label("Промпт для агента", "sectionTitle"), 1)
        self.glossary_copy = button("Скопировать промпт", self.copy_glossary_prompt, glyph="copy")
        self.glossary_copy.setMinimumWidth(self.glossary_copy.sizeHint().width())
        prompt_header.addWidget(self.glossary_copy)
        instructions.addLayout(prompt_header)
        self.glossary_prompt = QPlainTextEdit(AGENT_PROMPT)
        self.glossary_prompt.setReadOnly(True)
        self.glossary_prompt.setAccessibleName("Промпт для агента")
        self.glossary_prompt.setMinimumHeight(96)
        instructions.addWidget(self.glossary_prompt, 1)
        layout.addWidget(guide, 1)
        notice = label("Словарь применяется на компьютере при каждой новой расшифровке.", "small", True)
        notice.setWordWrap(True)
        layout.addWidget(notice)
        self.refresh_glossary()
        self.update_glossary_options()
        return page

    def refresh_glossary(self) -> None:
        exists = True
        valid = False
        try:
            name, count = glossary_summary(self.glossary_path.read_bytes())
        except FileNotFoundError:
            exists = False
            name, status = "Словарь не загружен", "Формат файла — JSON в UTF-8."
        except (OSError, GlossaryFormatError):
            name, status = "Не удалось прочитать словарь", "Загрузите исправленный JSON или удалите эту копию."
        else:
            status = f"Терминов в словаре — {count}"
            valid = True
        self.glossary_name.setText(name[:76] + ("…" if len(name) > 76 else ""))
        self.glossary_name.setToolTip(escape(name))
        self.glossary_status.setText(status)
        self.glossary_load.setText("Заменить JSON" if exists else "Загрузить JSON")
        self.glossary_delete.setVisible(exists)
        self.custom_glossary_enabled.setVisible(valid)

    def set_glossary_enabled(self, key: str, enabled: bool) -> None:
        self.settings.setValue(key, enabled)
        self.refresh_team_glossaries()

    def update_glossary_options(self) -> None:
        self.runtime.personal_glossary_enabled = self.personal_glossary_enabled.isChecked()
        disabled = frozenset(self.settings.value("glossary/disabledITTerms", [], type=list))
        built_in = self.runtime.it_glossary_terms()
        self.runtime.glossary_options = (
            self.default_glossary_enabled.isChecked(), self.custom_glossary_enabled.isChecked(), disabled,
        )
        self.default_glossary_terms.setEnabled(bool(built_in))
        count = sum(entry["term"] not in disabled for entry in built_in)
        if built_in:
            source = "С сервера" if self.runtime.server_it_terms is not None else "Встроенный словарь"
            self.default_glossary_status.setText(f"{source} · выбрано {count} из {len(built_in)} терминов")
        else:
            self.default_glossary_status.setText("Словарь недоступен")

    def choose_default_terms(self) -> None:
        entries = self.runtime.it_glossary_terms()
        dialog = QDialog(self)
        dialog.setWindowTitle("Термины IT-словаря")
        dialog.resize(520, 540)
        layout = column(dialog, (20, 20, 20, 20), 12)
        search = QLineEdit()
        search.setObjectName("historySearch")
        search.setPlaceholderText("Поиск по термину и вариантам")
        search.setAccessibleName("Поиск по терминам IT-словаря")
        layout.addWidget(search)
        terms = QListWidget()
        terms.setAccessibleName("Термины IT-словаря")
        layout.addWidget(terms)
        disabled = self.runtime.glossary_options[2]
        for entry in entries:
            name = entry["term"]
            item = QListWidgetItem(name, terms)
            item.setCheckState(Qt.CheckState.Unchecked if name in disabled else Qt.CheckState.Checked)
            aliases = ", ".join(entry.get("variants", []))
            item.setToolTip(escape(aliases))
            item.setData(Qt.ItemDataRole.UserRole, f"{name} {aliases}".casefold().replace("ё", "е"))

        def filter_terms(query: str) -> None:
            needles = search_terms(query)
            for index in range(terms.count()):
                item = terms.item(index)
                item.setHidden(not all(needle in item.data(Qt.ItemDataRole.UserRole) for needle in needles))

        search.textChanged.connect(filter_terms)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Сохранить")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            disabled = {
                item.text() for i in range(terms.count())
                if (item := terms.item(i)).checkState() == Qt.CheckState.Unchecked
            }
            self.settings.setValue("glossary/disabledITTerms", sorted(disabled))
            self.update_glossary_options()
        dialog.deleteLater()

    def choose_glossary(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(self, "Выберите словарь", "", "Словарь JSON (*.json)")
        if not filename:
            return
        try:
            import_glossary(Path(filename), self.glossary_path)
        except (OSError, GlossaryFormatError) as error:
            QMessageBox.warning(self, "Не удалось загрузить словарь", str(error))
            return
        self.refresh_glossary()

    def delete_glossary(self) -> None:
        if QMessageBox.question(
            self, "Удаление словаря", "Удалить словарь из Dictator?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        try:
            self.glossary_path.unlink(missing_ok=True)
        except OSError as error:
            QMessageBox.warning(self, "Не удалось удалить словарь", str(error))
            return
        self.refresh_glossary()

    def copy_glossary_prompt(self) -> None:
        QApplication.clipboard().setText(AGENT_PROMPT)
        self.glossary_copy.setText("Промпт скопирован")
        QTimer.singleShot(2500, self.glossary_copy, lambda: self.glossary_copy.setText("Скопировать промпт"))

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
        self.history_empty_action = button("Добавить аудио или видео", lambda: self.navigate(self.upload_page), "primary")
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
        self.voice_reprocess = button("Обработка", self.voice_actions)
        self.voice_reprocess.hide()
        actions.addWidget(self.voice_reprocess)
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
        self.voice_toolbar = QWidget()
        toolbar = QHBoxLayout(self.voice_toolbar)
        toolbar.setContentsMargins(0, 0, 0, 0)
        self.voice_filter = QComboBox()
        self.voice_filter.setAccessibleName("Реплики участника")
        self.voice_filter.currentIndexChanged.connect(self.render_voice_text)
        self.voice_filter.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        toolbar.addWidget(self.voice_filter, 1)
        self.voice_menu_button = button("Участник", lambda: self.voice_menu(self.voice_filter.currentData()))
        toolbar.addWidget(self.voice_menu_button)
        self.voice_echo = QCheckBox("Повторы")
        self.voice_echo.setAccessibleName("Показать повторы из-за эха")
        self.voice_echo.toggled.connect(self.render_voice_text)
        toolbar.addWidget(self.voice_echo)
        reader_layout.addWidget(self.voice_toolbar)
        self.voice_toolbar.hide()
        self.transcript = QTextBrowser()
        self.transcript.setOpenLinks(False)
        self.transcript.anchorClicked.connect(self.transcript_link)
        self.transcript.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

        def transcript_menu(point):
            menu = self.transcript.createStandardContextMenu()
            menu.addSeparator()
            edit = menu.addAction("Исправить и запомнить…")
            edit.setEnabled(self.correct_text_button.isEnabled())
            item = menu.addAction("Предложить термин")
            selected = menu.exec(self.transcript.viewport().mapToGlobal(point))
            if selected == edit:
                correct_selection(self)
            elif selected == item:
                self.propose_term()
            menu.deleteLater()

        self.transcript.customContextMenuRequested.connect(transcript_menu)
        actions = QHBoxLayout()
        self.correct_text_button = button("Исправить…", lambda: correct_selection(self), "back")
        self.correct_text_button.setToolTip("Исправить выделенный текст и запомнить замену в личном словаре")
        self.correct_text_button.setEnabled(False)
        self.transcript.copyAvailable.connect(
            lambda selected: self.correct_text_button.setEnabled(selected and bool(self.transcript_text))
        )
        actions.addWidget(self.correct_text_button)
        self.team_term_action = button("Предложить термин", self.propose_term, "back")
        actions.addWidget(self.team_term_action)
        actions.addStretch()
        reader_layout.addLayout(actions)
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
        footer = QHBoxLayout()
        footer.addWidget(self.detail_notice, 1)
        self.detail_notice.setWordWrap(True)
        self.detail_cancel = button("Отменить обработку", self.cancel)
        self.detail_cancel.hide()
        footer.addWidget(self.detail_cancel)
        layout.addLayout(footer)
        return page

    def navigate(self, page: QWidget) -> bool:
        if (page is not self.detail_page and self.pages.currentWidget() is self.detail_page
                and not self.save_note(quiet=True)):
            return False
        if page is not self.detail_page and self.pages.currentWidget() is self.detail_page:
            self.stop_replica()
            self.voice_undo = None
        self.pages.setCurrentWidget(page)
        self.nav_upload.setChecked(page is self.upload_page)
        self.nav_history.setChecked(page in (self.history_page, self.detail_page))
        self.nav_voices.setChecked(page is self.voices_page)
        if page is self.voices_page:
            self.refresh_voice_library()
        self.nav_directory.setChecked(page is self.directory_page)
        if page is self.directory_page:
            self.render_directory()
            self.team.refresh_directory()
        self.nav_glossary.setChecked(page is self.glossary_page)
        self.nav_team.setChecked(page is self.team_page)
        self.nav_settings.setChecked(page is self.settings_page)
        self.rail_activity.setVisible(self.task is not None and page is not self.upload_page)
        return True

    def load_history(self) -> None:
        self.records = {record.id: record for record in self.history.list()}
        self.transcribed = {
            r.id for r in self.records.values() if (self.history.transcripts / r.transcript_name).is_file()
        }
        for record in self.records.values():
            if record.audio_name and record.id not in self.durations:
                length = flac_duration(self.history.audio / record.audio_name)
                if length is not None:
                    self.durations[record.id] = duration_text(length)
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
            info = self.durations.get(record.id, "—") if record.audio_name else format_date(record)
            found = record.id in self.transcribed
            status = "Расшифровано" if found else ("Записано" if record.audio_name else "Нет TXT")
            item.setData(Qt.ItemDataRole.UserRole + 1, (preview, info, status, bool(record.audio_name)))
            item.setData(Qt.ItemDataRole.AccessibleTextRole, f"{record.source_name}, {info}, {status}")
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
        if self.history.has_samples(identifier):
            files += ", а также образцы голосов из этой записи"
        dialog.setInformativeText(f"{files} будут удалены.")
        remove = dialog.addButton("Удалить", QMessageBox.ButtonRole.DestructiveRole)
        cancel = dialog.addButton("Отмена", QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(cancel)
        dialog.setEscapeButton(cancel)
        dialog.exec()
        if dialog.clickedButton() != remove:
            return
        try:
            if self.selected == record.id:
                self.stop_replica()
            self.history.delete(record.id)
            self.voice_matches.clear()
        except (OSError, sqlite3.Error, ValueError) as error:
            QMessageBox.warning(self, "Не удалось удалить запись", str(error))
            return
        for identifier, draft in self.team.drafts().items():
            if (draft.get("local") or {}).get("record") == record.id:
                self.team.remove_draft(identifier)
        references = self.team.cache.get("voice_references", private=True) or {}
        if any(value["record"] == record.id for value in references.values()):
            self.team.cache.put("voice_references", {
                key: value for key, value in references.items() if value["record"] != record.id
            }, private=True)
        self.durations.pop(record.id, None)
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
        self.stop_replica()
        self.voice_undo = None
        self.selected = record.id
        self.record_title.setText(record.source_name)
        self.record_date.setText(self.durations.get(record.id, "") if record.audio_name else format_date(record))
        self.record_date.setVisible(bool(self.record_date.text()))
        self.detail_notice.clear()
        self.detail_cancel.setVisible(self.task is not None and
                                      (self.processing_meeting(identifier) or self.operation.startswith(("voices_", "team_voice_"))))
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
            have_audio and not processing and not path.is_file() and self.capture_available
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
        self.set_voice_detail(record, bool(self.transcript_text))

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

    def build_tray(self) -> None:
        self.tray = QSystemTrayIcon(tray_icon(self.tray_choice.currentData()), self)
        menu = QMenu(self)
        menu.addAction("Открыть", self.open_from_tray)
        if self.capture_available:
            self.tray_record = menu.addAction("Начать запись", self.toggle_tray_recording)
        self.tray.setToolTip("Dictator")
        menu.addAction("Выход", self.exit_from_tray)
        menu.aboutToShow.connect(self.update_meeting_controls)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self.tray_activated)
        self.update_meeting_controls()
        self.tray.show()

    def changeEvent(self, event):
        super().changeEvent(event)
        if (event.type() == QEvent.Type.WindowStateChange and self.isMinimized()
                and sys.platform in {"win32", "linux"}):
            QTimer.singleShot(0, self.minimize_to_tray)

    def minimize_to_tray(self) -> None:
        if self.isMinimized() and QSystemTrayIcon.isSystemTrayAvailable():
            if self.tray is None:
                self.build_tray()
            # Hiding a Linux window also removes its entry from the dock.
            if sys.platform == "win32":
                self.hide()

    def open_from_tray(self) -> None:
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()

    def tray_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.open_from_tray()

    def toggle_tray_recording(self) -> None:
        if self.meeting_stop is not None:
            self.stop_meeting()
        elif self.meeting_record.isEnabled():
            self.start_meeting()

    def exit_from_tray(self) -> None:
        if self.task is not None:
            self.open_from_tray()
            if self.operation == "meeting":
                if self.exit_after_meeting or QMessageBox.question(
                    self, "Выход", "Сохранить текущую запись и закрыть Dictator после обработки?",
                ) != QMessageBox.StandardButton.Yes:
                    return
                # A worker can finish while the confirmation runs its event loop.
                if self.task is not None and self.operation == "meeting":
                    self.exit_after_meeting = True
                    self.stop_meeting()
                    return
        if self.close():
            QApplication.quit()

    def update_meeting_controls(self) -> None:
        if not self.capture_available:
            return
        idle = self.task is None and self.ready
        pending = idle and self.runtime.has_pending_meeting()
        available = self.device_task is None and self.ready
        can_select = available and self.meeting_stop is None
        self.mic_choice.setEnabled(can_select)
        self.output_choice.setEnabled(can_select)
        self.meeting_refresh.setEnabled(can_select)
        self.meeting_recover.setVisible(pending)
        self.record_heading.setText("Восстановление" if pending else "Записать встречу")
        self.meeting_record.setVisible(not pending)
        microphone, output = self.mic_choice.currentData(), self.output_choice.currentData()
        configured = None not in (microphone, output) and (microphone, output) != ("off", "off")
        can_record = idle and available and configured and not pending
        self.meeting_record.setEnabled(can_record)
        if self.tray is not None:
            recording = self.meeting_stop is not None
            self.tray_record.setText("Остановить запись" if recording else "Начать запись")
            self.tray_record.setEnabled(recording or can_record)
            self.tray.setToolTip("Dictator — запись" if recording else "Dictator")
        if pending:
            hint = "Найдена незавершённая запись"
        elif not available:
            hint = "Поиск устройств…"
        elif not configured:
            hint = "Выберите устройства в настройках"
        else:
            hint = ("Только звук Mac" if microphone == "off" else
                    "Только микрофон" if output == "off" else "Микрофон и звук компьютера")
            if self.runtime.voice_options[0]:
                hint += " · разделение голосов"
        self.record_hint.setText(hint)
        self.retry_meeting.setEnabled(idle)
        if self.operation in MEETING_JOBS:
            self.cancel_button.setVisible(self.operation != "meeting" or self.meeting_saved is not None)

    def refresh_devices(self) -> None:
        if not self.ready or self.device_task is not None or self.meeting_stop is not None:
            return
        task = self.device_task = Task()
        self.device_status.setText("Поиск устройств…")
        self.update_meeting_controls()

        def run() -> None:
            try:
                devices = self.runtime.meeting_devices(task)
            except Cancelled:
                return
            except Exception as error:
                self.events.put(("devices", None, str(error)))
            else:
                self.events.put(("devices", devices, ""))

        threading.Thread(target=run, daemon=True).start()

    def save_devices(self) -> None:
        for key, choice in (("microphone", self.mic_choice), ("output", self.output_choice)):
            if choice.currentData() is not None:
                self.settings.setValue(key, choice.currentData())
        self.settings.sync()
        self.device_status.setText("Настройки сохранены" if self.settings.status() == QSettings.Status.NoError
                                   else "Не удалось сохранить настройки")
        self.update_meeting_controls()

    def fill_devices(self, devices: dict | None, error: str) -> None:
        self.device_task = None
        for key, choice in (("microphone", self.mic_choice), ("output", self.output_choice)):
            choice.blockSignals(True)
            choice.clear()
            if devices:
                for identifier, name in devices[key + "s"]:
                    choice.addItem(name, identifier)
                previous = self.settings.value(key)
                index = choice.findData(previous or devices["default_" + key])
                # Never silently replace a device explicitly chosen by the user.
                choice.setCurrentIndex(index if previous else max(0, index))
            choice.blockSignals(False)
        if error:
            message = "Не удалось получить список устройств. Проверьте подключение и повторите поиск."
        elif self.mic_choice.currentData() == self.output_choice.currentData() == "off":
            message = "Включите хотя бы один источник звука."
        elif self.mic_choice.currentData() is None or self.output_choice.currentData() is None:
            message = "Выберите доступный микрофон и устройство воспроизведения."
        else:
            message = "Изменения сохраняются автоматически."
        self.device_status.setToolTip(error[-1500:])
        self.device_status.setText(message)
        self.update_meeting_controls()

    def start_meeting(self) -> None:
        if self.task is not None or not self.ready or self.device_task is not None:
            return
        microphone, speaker = self.mic_choice.currentData(), self.output_choice.currentData()
        if microphone is None or speaker is None or microphone == speaker == "off":
            return
        stop = self.meeting_stop = threading.Event()
        self.start("meeting", lambda task, progress: self.runtime.record_meeting(
            microphone, speaker, self.history, task, stop, progress,
            lambda data: self.events.put(("meeting_capture", data)),
            lambda record: self.events.put(("meeting_audio", record)),
        ))

    def toggle_pause(self) -> None:
        if self.meeting_stop is not None and self.task is not None and self.task.set_paused(not self.paused):
            self.meeting_pause.setEnabled(False)

    def show_capture(self, capture: dict) -> None:
        paused = capture.get("paused", False)
        if paused != self.paused or capture.get("recording"):
            self.paused = paused
            self.meeting_pause.setText("Продолжить" if paused else "Пауза")
            self.meeting_pause.setIcon(icon("play" if paused else "pause"))
            self.meeting_pause.setEnabled(True)
            self.capture_status.setText("На паузе" if paused else "Идёт запись")
        if "levels" in capture:
            self.mic_level.setValue(capture["levels"][0])
            self.output_level.setValue(capture["levels"][1])
        stamp = duration_text(capture.get("elapsed", 0))
        self.meeting_time.setText(stamp)
        self.rail_activity.setText(f"{self.capture_status.text()} · {stamp}")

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
        if record is not None and self.ready and self.task is None and self.navigate(self.upload_page):
            self.start("meeting_retry", lambda task, progress: self.runtime.transcribe_meeting(
                record, self.history, task, progress,
            ))
            self.meeting_saved = record

    def choose_file(self) -> None:
        if not self.ready or self.task is not None:
            return
        filename, _ = QFileDialog.getOpenFileName(self, "Выберите аудио или видео", "", MEDIA_FILTERS)
        if filename:
            self.start_media(Path(filename))

    def start_media(self, path: Path) -> bool:
        if not self.ready or self.task is not None:
            return False
        if not path.is_file():
            QMessageBox.warning(self, "Выбор файла", "Выберите аудио или видео.")
            return False
        if not self.navigate(self.upload_page):
            return False
        self.start("media", lambda task, progress: self.runtime.transcribe(path, self.history, task, progress), path.name)
        return True

    def prepare(self) -> None:
        if self.task is None:
            self.start("prepare", self.runtime.prepare)

    def start(self, operation, work, filename: str = "") -> None:
        task = self.task = Task()
        if operation in MEETING_JOBS | {"media", "voices_preview"}:
            self.runtime.capture_glossary(task)
        self.operation = operation
        self.choose_button.setEnabled(False)
        self.drop.setAcceptDrops(False)
        self.cancel_button.setEnabled(True)
        self.error_button.hide()
        self.retry_button.hide()
        self.upload_notice.clear()
        self.cancel_button.show()
        self.meeting_saved = None
        if self.settings_page is not None:
            self.voice_toggle.setEnabled(False)
            self.voice_mode.setEnabled(False)
            self.voice_profiles_toggle.setEnabled(False)
        self.update_voice_library_actions()
        self.update_directory_voice()
        self.voice_menu_button.setEnabled(False)
        self.voice_reprocess.setEnabled(False)
        heading, stage = {
            "prepare": ("Подготовка приложения", "Инициализация"),
            "media": ("Расшифровка файла", "Открытие файла"),
            "meeting": ("Запись встречи", "Подключение устройств"),
            "meeting_recover": ("Восстановление встречи", "Сохранение аудиозаписи"),
            "meeting_retry": ("Расшифровка встречи", "Подготовка аудиозаписи"),
            "voices_preview": ("Обработка голосов", "Подготовка аудио"),
            "voices_matches": ("Знакомые голоса", "Поиск образцов"),
            "voices_sample": ("Сохранение образца", "Подготовка аудио"),
            "voices_relink": ("Привязка исходного файла", "Открытие файла"),
            "team_voice_find": ("Командные голоса", "Сравнение голосов"),
        }[operation]
        self.job_title.setText(heading)
        self.job_filename.setText(filename)
        self.job_filename.setVisible(bool(filename))
        self.rail_activity.setVisible(self.pages.currentWidget() is not self.upload_page)
        if operation == "meeting":
            self.paused = False
            self.mic_level.parentWidget().setVisible(self.mic_choice.currentData() != "off")
            self.output_level.parentWidget().setVisible(self.output_choice.currentData() != "off")
            self.capture_status.setText(stage)
            self.rail_activity.setText(stage)
            self.meeting_time.setText("00:00:00")
            self.meeting_pause.setText("Пауза")
            self.meeting_pause.setIcon(icon("pause"))
            self.meeting_pause.setEnabled(False)
            self.upload_states.setCurrentWidget(self.capture_page)
        else:
            self.show_progress(stage, None)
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
                event = "media_error" if operation == "media" and isinstance(error, MediaError) else "error"
                self.events.put((event, operation, str(error)))
            else:
                self.events.put(("done", operation, result))

        threading.Thread(target=run, daemon=True).start()

    def show_progress(self, stage: str, amount: float | None) -> None:
        if self.meeting_stop is not None and self.meeting_stop.is_set():
            self.meeting_stop = None
            self.job_title.setText("Обработка встречи")
            self.update_meeting_controls()
        self.upload_states.setCurrentIndex(1)
        self.rail_activity.setText(stage)
        self.job_stage.setText(stage)
        if self.pages.currentWidget() is self.detail_page and (
            self.operation.startswith(("voices_", "team_voice_")) or self.processing_meeting(self.selected)
        ):
            self.detail_notice.setText(stage)
            self.detail_cancel.show()
        self.job_percent.setText("" if amount is None else f"{int(amount)}%")
        meter = self.progress
        if amount is None:
            meter.setRange(0, 0)
        else:
            meter.setRange(0, 100)
            meter.setValue(max(0, min(100, int(amount))))

    def poll(self) -> None:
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
            if event == "devices":
                self.fill_devices(*data)
                continue
            if event == "meeting_capture":
                if self.meeting_stop is not None and not self.meeting_stop.is_set():
                    self.show_capture(*data)
                continue
            if event == "meeting_audio":
                self.meeting_saved, = data
                self.load_history()
                self.update_meeting_controls()
                continue
            if self.closing:
                self.task = None
                if self.close():
                    QApplication.quit()
                return
            self.finish(event, *data)

    def finish(self, event: str, operation: str, result=None) -> None:
        self.task = None
        self.operation = ""
        self.rail_activity.hide()
        self.upload_states.setCurrentIndex(0)
        self.detail_cancel.hide()
        if self.settings_page is not None:
            self.voice_toggle.setEnabled(True)
            self.update_meeting_controls()
            self.voice_mode.setEnabled(self.runtime.voice_options[0])
            self.voice_profiles_toggle.setEnabled(self.runtime.voice_options[0])
        self.update_voice_library_actions()
        self.update_directory_voice()
        self.voice_menu_button.setEnabled(self.voice_filter.count() > 1)
        self.voice_reprocess.setEnabled(self.ready)
        if operation.startswith("team_voice_"):
            notice = self.finish_team_voice(event, result)
        elif operation.startswith("voices_"):
            notice = self.finish_voice_job(event, operation, result)
        elif operation in MEETING_JOBS:
            notice = self.finish_meeting(event, result)
        elif event == "media_error":
            notice = result
        elif event == "error":
            self.error = str(result)
            self.error_button.show()
            notice = "Не удалось подготовить приложение" if operation == "prepare" else "Не удалось обработать файл"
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
            notice = "В файле не обнаружена речь"
        self.upload_notice.setText(notice)
        self.choose_button.setEnabled(self.ready)
        self.drop.setAcceptDrops(self.ready)
        self.retry_button.setVisible(not self.ready)
        self.update_meeting_controls()
        if self.capture_available and operation == "prepare" and self.ready:
            self.refresh_devices()
        record = result.record if isinstance(result, MeetingResult) else result
        if operation == "meeting" and self.exit_after_meeting:
            self.exit_after_meeting = False
            if event == "done":
                self.exit_from_tray()
                return
        if (isinstance(record, Recording) and self.selected == record.id
                and self.pages.currentWidget() is self.detail_page and self.runtime.voice_options[2]):
            self.request_voice_matches(record)

    def finish_voice_job(self, event, operation, result) -> str:
        if event == "error":
            notice = str(result) if isinstance(result, str) and len(result) < 280 else "Обработка голосов не удалась."
        elif event == "cancelled":
            notice = "Операция отменена."
        elif operation == "voices_preview":
            self.show_voice_preview(result)
            return "Проверка новой версии завершена."
        elif operation == "voices_sample":
            identifier, speaker, confirmed = result
            notice = "Имя подтверждено, образец добавлен." if confirmed else "Образец добавлен."
            notice += " Статус синхронизации — в разделе «Голоса»."
            if confirmed:
                self.voice_matches.get(identifier, {}).pop(speaker, None)
                if self.selected == identifier and identifier in self.records:
                    self.display_transcript(self.records[identifier])
                self.queue_search()
            if self.pages.currentWidget() is self.voices_page:
                self.refresh_voice_library()
            self.voice_sync.sync()
        elif operation == "voices_relink":
            notice = "Исходный файл привязан."
            if self.selected == result.id:
                self.display_transcript(result)
        else:
            identifier, revision, matches = result
            document = self.history.speaker_document(identifier)
            if document and document["revision"] == revision and self.runtime.voice_options[2]:
                self.voice_matches[identifier] = matches
                if self.selected == identifier:
                    self.render_voice_text()
            notice = "Проверьте подсказки у подписей участников." if matches else "Знакомые голоса не найдены."
        if self.pages.currentWidget() is self.detail_page:
            self.detail_notice.setText(notice)
        return notice

    def finish_meeting(self, event: str, result) -> str:
        self.meeting_stop = None
        self.mic_level.setValue(0)
        self.output_level.setValue(0)
        if event == "error":
            self.error = str(result)
            self.error_button.show()
            if self.meeting_saved is not None:
                notice = "Аудио сохранено в истории. Не удалось сформировать стенограмму."
            elif self.runtime.has_pending_meeting():
                notice = "Не удалось обработать запись. Её можно сохранить повторно."
            elif sys.platform == "darwin" and self.error:
                notice = self.error[:280]
            else:
                notice = "Не удалось записать встречу. Проверьте устройства в настройках."
        elif event == "cancelled":
            notice = "Аудиозапись сохранена в истории" if self.meeting_saved else "Операция отменена"
        elif isinstance(result, MeetingResult):
            self.load_history()
            found = result.record.id in self.transcribed
            notice = "Аудиозапись и стенограмма сохранены" if found else "Аудиозапись сохранена. Речь не обнаружена."
            if result.warning:
                self.error = result.warning
                self.error_button.show()
                notice = result.warning
        else:
            notice = "Запись не содержит аудио"
        if isinstance(result, MeetingResult) and self.pages.currentWidget() is self.upload_page:
            self.open_record(result.record.id)
            self.detail_notice.setText(notice)
        elif (self.meeting_saved is not None and self.selected == self.meeting_saved.id
                and self.pages.currentWidget() is self.detail_page):
            # The user can edit the note while speech recognition runs.
            self.display_transcript(self.meeting_saved)
            self.detail_notice.setText(notice)
        self.meeting_saved = None
        return notice

    def show_error(self) -> None:
        dialog = QMessageBox(QMessageBox.Icon.Warning, "Dictator", self.upload_notice.text(), parent=self)
        dialog.setDetailedText(self.error[-3000:])
        dialog.exec()

    def cancel(self) -> None:
        if self.task is not None:
            self.cancel_button.setEnabled(False)
            self.show_progress("Отмена…", None)
            self.task.cancel()

    def closeEvent(self, event):
        if not self.save_note(quiet=True):
            event.ignore()
        elif self.task is None:
            self.team.cancel_browser()
            if self.device_task is not None:
                self.device_task.cancel()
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
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    app = QApplication(sys.argv)
    app.setApplicationName("Dictator")
    app.setApplicationVersion(VERSION)
    if sys.platform == "linux":
        app.setDesktopFileName(APP_ID)
    if sys.platform != "darwin":
        app.setWindowIcon(application_icon())
    apply_theme(app)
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
