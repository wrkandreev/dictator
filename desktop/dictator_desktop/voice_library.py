"""Known voices, their publication status and source recordings."""

import sqlite3
from collections import Counter

from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QHeaderView, QInputDialog, QLineEdit, QMenu, QMessageBox, QVBoxLayout, QWidget,
)

from .team_ui import YES, action, card, text_label
from .ui import catalog_selection, catalog_table, fill_catalog_table


STATES = {
    "local": ("Локальный", "Образец сохранён на компьютере."),
    "queued": ("В очереди", "Образец отправится при подключении к серверу."),
    "waiting_contact": ("Нужен контакт", "Добавьте контакт в справочнике или выберите существующего."),
    "ambiguous": ("Выбрать контакт", "Для этого имени найдено несколько контактов."),
    "waiting_consent": ("Нужно подтверждение", "Администратор добавляет подтверждение для контакта."),
    "published": ("Опубликован", "Голос доступен участникам команды с доступом к компании."),
    "revoked": ("Отозван", "Образец отозван или срок подтверждения истёк."),
    "invalid": ("Нужен новый образец", "Сохраните новый образец из исходной записи."),
    "error": ("Повтор отправки", "Dictator повторит отправку автоматически."),
    "other_account": ("Другая учётная запись", "Образец связан с другой учётной записью команды."),
}


class VoiceLibrary:
    def build_voices(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(38, 34, 38, 24)
        layout.setSpacing(16)
        layout.addWidget(text_label("Голоса", "pageTitle"))
        toolbar = QHBoxLayout()
        self.voice_search = QLineEdit()
        self.voice_search.setPlaceholderText("Поиск по имени или компании")
        self.voice_search.setAccessibleName("Поиск знакомых голосов")
        toolbar.addWidget(self.voice_search, 1)
        self.voice_team_link = action("Подключить команду", lambda: self.navigate(self.team_page))
        toolbar.addWidget(self.voice_team_link)
        self.voice_add_sample = action("Добавить образец…", self.add_library_sample, "primary")
        toolbar.addWidget(self.voice_add_sample)
        layout.addLayout(toolbar)

        self.saved_voices = catalog_table("Знакомые голоса", ("Имя", "Компания", "Образцы", "Статус"))
        header = self.saved_voices.horizontalHeader()
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.library_profiles = {}
        self.library_sync = {}
        layout.addWidget(self.saved_voices, 1)
        self.voices_empty = text_label(muted=True)
        layout.addWidget(self.voices_empty)

        self.voice_sample_card, details = card(page)
        sources = QHBoxLayout()
        self.saved_samples = QComboBox()
        self.saved_samples.setAccessibleName("Запись с образцом")
        self.saved_samples.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.voice_source = action("Открыть запись", self.open_sample_record)
        sources.addWidget(self.saved_samples, 1)
        sources.addWidget(self.voice_source)
        details.addLayout(sources)

        buttons = QHBoxLayout()
        self.voice_rename = action("Переименовать", self.rename_library_voice)
        self.voice_delete = action("Удалить", lambda: None)
        delete = QMenu(self.voice_delete)
        delete.addAction("Выбранный образец", lambda: self.delete_library_voice("sample"))
        delete.addAction("Выбранный голос", lambda: self.delete_library_voice("profile"))
        delete.addAction("Все личные голоса", lambda: self.delete_library_voice("all"))
        self.voice_delete.setMenu(delete)
        self.voice_send = action("Синхронизировать", self.queue_selected_voice)
        buttons.addWidget(self.voice_rename)
        buttons.addWidget(self.voice_delete)
        buttons.addStretch()
        buttons.addWidget(self.voice_send)
        details.addLayout(buttons)

        self.voice_team_mode = text_label(muted=True)
        self.voice_contact = QComboBox()
        self.voice_contact.setAccessibleName("Контакт в команде")
        self.voice_contact.activated.connect(self.link_voice_contact)
        details.addWidget(self.voice_team_mode)
        details.addWidget(self.voice_contact)
        layout.addWidget(self.voice_sample_card)

        self.voice_search.textChanged.connect(self.render_voice_catalog)
        self.saved_voices.currentItemChanged.connect(self.fill_voice_samples)
        self.saved_samples.currentIndexChanged.connect(self.update_voice_library_actions)
        return page

    def refresh_voice_library(self):
        self.library_profiles = {profile["id"]: profile for profile in self.history.profiles(compatible_only=False)}
        self.render_voice_catalog()

    def refresh_visible_voices(self):
        if self.pages.currentWidget() is self.voices_page:
            self.render_voice_catalog()

    def sample_status(self, entry):
        if not entry:
            return "local"
        if entry["scope"] and entry["scope"] != self.voice_sync.scope:
            return "other_account"
        return entry["status"]

    def render_voice_catalog(self, *_):
        directory = self.team.directory
        companies = {item["id"]: item["name"] for item in directory["companies"]}
        contacts = {item["id"]: item for item in directory["contacts"]}
        counts = Counter(item["contact_id"] for item in directory["profiles"])
        self.library_sync = self.history.voice_sync_states()
        rows = []
        represented = set()
        for profile in self.library_profiles.values():
            entries = [self.library_sync.get(sample) for sample, _ in profile["samples"]]
            states = [self.sample_status(entry) for entry in entries]
            status = next((value for value in states if value != "published"), states[0])
            linked = {entry["contact"] for entry, state in zip(entries, states, strict=True)
                      if entry and state != "other_account" and entry["contact"]}
            contact = contacts.get(next(iter(linked)), {}) if len(linked) == 1 else {}
            company = companies.get(contact.get("company_id"), "—")
            own_published = states.count("published")
            team_count = counts.get(contact.get("id"), 0)
            if own_published and team_count:
                represented.add(contact["id"])
            count = str(len(entries))
            if own_published and team_count > own_published:
                count += f" / {team_count} в команде"
            rows.append((profile["id"], (profile["name"], company, count, STATES[status][0])))
        for contact_id, count in counts.items():
            if contact_id in contacts and contact_id not in represented:
                contact = contacts[contact_id]
                rows.append((f"team:{contact_id}", (contact["name"], companies.get(contact["company_id"], "—"),
                                                   count, "Командный")))
        query = self.voice_search.text().strip().casefold()
        rows = [(key, values) for key, values in rows if query in f"{values[0]} {values[1]}".casefold()]
        rows.sort(key=lambda row: row[1][0].casefold())
        fill_catalog_table(self.saved_voices, rows)
        self.voices_empty.setText(
            "По этому запросу ничего не найдено." if query else
            "Откройте запись, нажмите на имя рядом с репликой и выберите «Подтвердить и добавить образец»."
        )
        self.voices_empty.setVisible(not rows)
        self.voice_team_link.setVisible(not self.team.token)
        self.fill_voice_samples()

    def add_library_sample(self):
        key = catalog_selection(self.saved_voices)
        if key and key.startswith("team:"):
            self.add_voice_sample(contact_id=key.removeprefix("team:"))
        elif key:
            self.add_voice_sample(profile_id=key)

    def fill_voice_samples(self, *_):
        selected = self.saved_samples.currentData()
        self.saved_samples.blockSignals(True)
        self.saved_samples.clear()
        profile = self.library_profiles.get(catalog_selection(self.saved_voices), {})
        for identifier, source in profile.get("samples", []):
            self.saved_samples.addItem(source, identifier)
        self.saved_samples.setCurrentIndex(max(0, self.saved_samples.findData(selected)))
        self.saved_samples.blockSignals(False)
        self.voice_sample_card.setVisible(bool(profile))
        self.update_voice_library_actions()

    def update_voice_library_actions(self, *_):
        idle = self.task is None
        sample = self.saved_samples.currentData()
        key = catalog_selection(self.saved_voices)
        self.voice_add_sample.setEnabled(bool(idle and key and (sample or self.voice_sync.enabled)))
        self.voice_rename.setEnabled(idle and bool(sample))
        self.voice_delete.setEnabled(idle and bool(sample))
        self.voice_source.setEnabled(bool(sample))
        self.voice_contact.hide()
        entry = self.library_sync.get(sample)
        state = self.sample_status(entry)
        can_sync = self.voice_sync.enabled
        self.voice_send.setVisible(bool(sample and can_sync and state in {"local", "error"}))
        self.voice_send.setEnabled(idle)
        message = STATES[state][1]
        if sample == self.voice_sync.current and sample:
            message = "Публикуем образец…"
        if can_sync and state in {"waiting_contact", "ambiguous", "waiting_consent"}:
            self.voice_contact.clear()
            self.voice_contact.addItem("Выбрать контакт", None)
            for contact in self.voice_sync.contacts.values():
                self.voice_contact.addItem(f'{contact["name"]} · {contact["company"]}', contact["id"])
            self.voice_contact.setCurrentIndex(max(0, self.voice_contact.findData(entry["contact"])))
            self.voice_contact.setVisible(self.voice_contact.count() > 1)
        self.voice_team_mode.setText(message)

    def link_voice_contact(self, _):
        sample = self.saved_samples.currentData()
        contact = self.voice_contact.currentData()
        if sample and contact:
            self.history.set_voice_sync(sample, self.voice_sync.scope, contact, "queued")
            self.voice_sync.sync()

    def open_sample_record(self, *_):
        sample = self.history.voice_sample(self.saved_samples.currentData())
        if not sample or sample["record"] not in self.records:
            return
        self.open_record(sample["record"])
        if self.selected == sample["record"] and self.voice_document:
            self.voice_filter.setCurrentIndex(max(0, self.voice_filter.findData(sample["speaker"])))

    def queue_selected_voice(self):
        sample = self.saved_samples.currentData()
        if sample:
            self.history.queue_voice_sync(sample, self.voice_sync.scope)
            self.voice_sync.sync()

    def rename_library_voice(self):
        profile = self.library_profiles.get(catalog_selection(self.saved_voices))
        if not profile:
            return
        name, ok = QInputDialog.getText(self, "Переименовать голос", "Имя", text=profile["name"])
        if not ok:
            return
        try:
            self.history.rename_voice_profile(profile["id"], name)
        except (sqlite3.Error, ValueError) as error:
            QMessageBox.warning(self, "Голоса", str(error))
            return
        self.voice_matches.clear()
        self.refresh_voice_library()
        self.voice_sync.sync()

    def delete_library_voice(self, scope):
        profile = catalog_selection(self.saved_voices)
        sample = self.saved_samples.currentData() if scope == "sample" else None
        if (scope == "sample" and not sample) or (scope == "profile" and not profile) or self.task is not None:
            return
        targets = {"sample": "выбранный образец", "profile": "выбранный голос со всеми образцами",
                   "all": "все личные голоса со всеми образцами"}
        if QMessageBox.question(self, "Голоса", f"Удалить {targets[scope]} с компьютера?") != YES:
            return
        try:
            self.history.forget_voices(profile=profile if scope == "profile" else None, sample=sample)
        except sqlite3.Error as error:
            QMessageBox.warning(self, "Голоса", str(error))
            return
        self.voice_matches.clear()
        self.refresh_voice_library()
