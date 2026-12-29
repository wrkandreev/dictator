"""Team settings, proposal forms and meeting actions."""

import socket
import sys
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .speakers import EMBEDDING_VERSION
from .ui import preference_section, preferences_page

YES = QMessageBox.StandardButton.Yes


def packaged_server():
    if not getattr(sys, "frozen", False):
        return ""
    preset = Path(sys.executable).with_name("dictator-team-server.txt")
    if sys.platform == "darwin" and not preset.is_file():
        preset = preset.parent.parent / "Resources" / preset.name
    try:
        return preset.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return ""


def text_label(text="", style="", muted=False):
    item = QLabel(text)
    item.setTextFormat(Qt.TextFormat.PlainText)
    item.setObjectName(style)
    item.setProperty("muted", muted)
    item.setWordWrap(True)
    return item


def action(text, callback, style=""):
    result = QPushButton(text)
    result.setObjectName(style)
    result.clicked.connect(callback)
    return result


def card(parent):
    widget = QFrame(parent)
    widget.setObjectName("surface")
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(21, 17, 21, 17)
    layout.setSpacing(11)
    return widget, layout


def save_dialog(parent, title, caption):
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    dialog.setMinimumWidth(420)
    layout = QVBoxLayout(dialog)
    form = QFormLayout()
    layout.addLayout(form)
    status = text_label(muted=True)
    layout.addWidget(status)
    buttons = QDialogButtonBox()
    save = buttons.addButton(caption, QDialogButtonBox.ButtonRole.AcceptRole)
    save.setObjectName("primary")
    buttons.addButton("Отмена", QDialogButtonBox.ButtonRole.RejectRole)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    return dialog, form, save, status


class TeamControls:
    def build_team(self):
        page, layout = preferences_page("Команда")
        self.team_user = text_label(style="panelTitle")
        self.team_server = text_label(style="small", muted=True)
        self.team_logout = action("Выйти", self.leave_team, "danger")
        self.account_panel, account = card(page)
        profile = QHBoxLayout()
        profile.addWidget(self.team_user, 1)
        profile.addWidget(self.team_logout)
        account.addLayout(profile)
        account.addWidget(self.team_server)
        layout.addWidget(self.account_panel)

        self.team_form, box = preference_section(layout, "Подключение", "people")
        self.team_address = QLineEdit(self.team.base or self.settings.value("team/server", packaged_server(), type=str))
        self.team_address.setPlaceholderText("https://адрес-сервера")
        self.team_address.setAccessibleName("Адрес сервера команды")
        self.team_address.setClearButtonEnabled(True)
        server = QHBoxLayout()
        server.addWidget(text_label("Сервер"))
        server.addWidget(self.team_address, 1)
        box.addLayout(server)

        modes = QFrame()
        modes.setObjectName("switcher")
        switcher = QHBoxLayout(modes)
        switcher.setContentsMargins(3, 3, 3, 3)
        switcher.setSpacing(2)
        self.method_yandex = action("Яндекс ID", self.select_method, "method")
        self.method_local = action("Логин и пароль", self.select_method, "method")
        for item in (self.method_yandex, self.method_local):
            item.setCheckable(True)
            item.setAutoExclusive(True)
            switcher.addWidget(item, 1)
        box.addWidget(modes)
        self.team_local = QWidget()
        form = QFormLayout(self.team_local)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(10)
        self.team_login = QLineEdit(self.team.identity.get("username", ""))
        self.team_password = QLineEdit()
        self.team_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.team_password.returnPressed.connect(self.sign_in_team)
        form.addRow("&Логин", self.team_login)
        form.addRow("&Пароль", self.team_password)
        form.addRow("", action("Войти", self.sign_in_team, "primary"))
        box.addWidget(self.team_local)
        self.team_browser = QWidget()
        browser = QVBoxLayout(self.team_browser)
        browser.setContentsMargins(0, 0, 0, 0)
        browser.setSpacing(12)
        browser.addWidget(text_label("Выберите рабочую почту в браузере и подтвердите вход на этом устройстве.",
                                     muted=True))
        self.yandex_button = action("Войти через Яндекс", self.start_yandex, "primary")
        browser.addWidget(self.yandex_button, 0, Qt.AlignmentFlag.AlignLeft)
        box.addWidget(self.team_browser)
        self.method_yandex.setChecked(True)
        self.select_method()

        self.browser_panel, pending = preference_section(layout, "Подтверждение входа", "display")
        self.pairing_code = text_label(style="loginCode")
        self.pairing_code.setAccessibleName("Код подтверждения устройства")
        pending.addWidget(self.pairing_code)
        self.browser_cancel = action("Отменить вход", lambda: self.team.cancel_browser())
        pending.addWidget(self.browser_cancel, 0, Qt.AlignmentFlag.AlignLeft)

        self.team_check = action("Проверить", self.team.check, "back")
        self.sync_panel, sync = preference_section(layout, "Синхронизация", "sync", self.team_check)
        self.sync_summary = text_label(style="sectionTitle")
        sync.addWidget(self.sync_summary)
        self.team_details = text_label(style="small", muted=True)
        sync.addWidget(self.team_details)
        self.team_update = action("Загрузить изменения", self.team.update, "primary")
        self.team_later = action("Позже", self.defer_team)
        row = QHBoxLayout()
        row.addWidget(self.team_update)
        row.addWidget(self.team_later)
        row.addStretch()
        sync.addLayout(row)
        self.team_health = text_label(muted=True)
        layout.addWidget(self.team_health)
        self.team_error = text_label(style="loginError")
        layout.addWidget(self.team_error)
        self.resources_panel, resources = preference_section(layout, "Данные команды", "book")
        self.resource_counts = []
        for title, target in (("Словари", self.glossary_page), ("Справочник", self.directory_page),
                              ("Голоса", self.voices_page)):
            line = QHBoxLayout()
            line.addWidget(text_label(title, "sectionTitle"), 1)
            count = text_label(muted=True)
            self.resource_counts.append(count)
            line.addWidget(count)
            link = action("Открыть", lambda _, dest=target: self.navigate(dest), "back")
            link.setAccessibleName("Открыть раздел «" + title + "»")
            line.addWidget(link)
            resources.addLayout(line)
        self.team_hint = text_label("После входа Dictator загрузит общие словари и доступные контакты. "
                                    "Записи и стенограммы останутся на этом компьютере.", "small", True)
        layout.addWidget(self.team_hint)
        layout.addStretch()
        return page

    def select_method(self):
        local = self.method_local.isChecked()
        self.team_local.setVisible(local)
        self.team_browser.setVisible(not local)
        if not local:
            self.team_password.clear()
        if hasattr(self, "team_error"):
            self.team_error.hide()
            self.team_health.hide()

    def show_login_error(self, message):
        self.team_health.hide()
        self.team_error.setText(message)
        self.team_error.show()

    def start_yandex(self):
        if self.team.busy:
            return
        if self.team.identity and self.team.drafts() and QMessageBox.question(
            self, "Смена учётной записи", "При входе под другой учётной записью черновики прежней команды "
            "будут удалены. Продолжить?",
        ) != YES:
            return
        try:
            self.team.start_browser(self.team_address.text().strip(), socket.gethostname()[:100] or "Dictator")
        except ValueError as error:
            self.show_login_error(str(error))
            self.team_address.setFocus()

    def sign_in_team(self):
        if self.team.busy:
            return
        base, login, password = self.team_address.text().strip(), self.team_login.text().strip(), self.team_password.text()
        if not (base and login and password):
            self.show_login_error("Укажите адрес сервера, логин и пароль.")
            return
        different = self.team.identity and (
            self.team.identity["username"].casefold() != login.casefold() or self.team.base != base.rstrip("/")
        )
        if different and self.team.drafts() and QMessageBox.question(
            self, "Смена учётки", "При смене учётки черновики прежней команды будут удалены. Продолжить?",
        ) != YES:
            return

        def required(address, form):
            value, ok = QInputDialog.getText(self, "Первый вход", "Задайте новый пароль",
                                             QLineEdit.EchoMode.Password)
            if ok and value:
                self.team.change_password(address, form, value, lambda new: self.team.login(
                    address, login, new, socket.gethostname()[:100], required,
                ))
            else:
                self.team.status = "Для входа смените временный пароль."
                self.team.changed.emit()

        try:
            self.team.login(base, login, password, socket.gethostname()[:100], required)
        except ValueError as error:
            self.show_login_error(str(error))
            return
        self.team_password.clear()

    def leave_team(self):
        if self.team.drafts() and QMessageBox.question(
            self, "Выход из команды", "При выходе удалятся локальные черновики команды. Продолжить?",
        ) != YES:
            return
        self.team.logout()

    def defer_team(self):
        self.deferred_team = (self.team.state["glossary"]["revision"], self.team.state["directory"]["revision"])
        self.team_notice.hide()

    def refresh_team(self):
        team = self.team
        online = bool(team.token)
        pending = team.browser_login is not None
        self.account_panel.setVisible(bool(team.identity) and not pending)
        if team.identity:
            self.team_user.setText(f"{team.state.get('team_name', 'Тензум')} · {team.identity['username']}")
            self.team_server.setText(team.base)
            self.settings.setValue("team/server", team.base)
        self.team_logout.setEnabled(not team.busy)
        self.team_form.setVisible(not online and not pending)
        self.team_form.setEnabled(not team.busy)
        self.browser_panel.setVisible(pending)
        self.pairing_code.setText((team.browser_login or {}).get("code", ""))
        self.team_hint.setVisible(not online and not pending)
        self.sync_panel.setVisible(online)
        self.resources_panel.setVisible(online)
        self.team_health.setText(team.status)
        self.team_health.setVisible(not online and bool(team.status) and not team.error)
        self.team_error.setText(team.error)
        self.team_error.setVisible(bool(team.error))
        if online:
            self.sync_summary.setText("Синхронизация…" if team.busy else (
                "Не удалось обновить данные" if team.error else team.status
            ))
            directory = team.directory
            totals = (len(team.glossaries), len(directory["contacts"]), len(directory["profiles"]))
            for count, value in zip(self.resource_counts, totals, strict=True):
                count.setText(str(value))
        info = []
        if team.checked:
            checked = datetime.fromisoformat(team.checked).astimezone()
            info.append(f"Последняя проверка {checked:%d.%m.%Y в %H:%M}")
        if online and team.cache.secure_failed:
            info.append("Защищённое хранилище недоступно. После закрытия потребуется новый вход.")
        if team.updates:
            glossary, directory = team.state["glossary"], team.state["directory"]
            info.append(f'Термины +{glossary.get("added", 0)} · изменено {glossary.get("changed", 0)} · '
                        f'удалено {glossary.get("removed", 0)} · изменения контактов {directory["changed_contacts"]}')
        self.team_details.setText("\n".join(info))
        self.team_details.setVisible(bool(info))
        for button in (self.team_check, self.team_update, self.team_later):
            button.setEnabled(not team.busy)
        self.team_later.setVisible(online and team.updates)
        self.team_update.setVisible(online and (team.updates or team.glossary_catalog is None))
        notice_revision = (team.state.get("glossary", {}).get("revision"),
                           team.state.get("directory", {}).get("revision"))
        self.team_notice.setVisible(online and team.updates and notice_revision != getattr(self, "deferred_team", None))
        self.refresh_team_glossaries()

    def team_glossary_setting(self, identifier):
        if identifier == "tenzum":
            return "team/glossary"
        return f'team/glossaries/{self.team.identity.get("team_id", "")}/{identifier}'

    def refresh_team_glossaries(self):
        entries = self.team.glossaries
        it = next((entry for entry in entries if entry["id"] == "it"), None)
        self.runtime.server_it_terms = it["snapshot"]["terms"] if it else None
        self.update_glossary_options()
        dictionaries = [entry for entry in entries if entry["id"] != "it"]
        signature = tuple((self.team_glossary_setting(entry["id"]), entry["revision"], entry["name"])
                          for entry in dictionaries)
        if self.team_glossary_rows_key != signature:
            self.team_glossary_rows_key = signature
            body = QWidget()
            layout = QVBoxLayout(body)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(2)
            sections = {"Персоны": [], "Словарь": []}
            for entry, (key, _, name) in zip(dictionaries, signature, strict=True):
                section = "Персоны" if name.casefold().split(maxsplit=1)[:1] == ["персоны"] else "Словарь"
                sections[section].append((entry, key, name))
            for title, items in sections.items():
                if not items:
                    continue
                if layout.count():
                    layout.addSpacing(8)
                layout.addWidget(text_label(title, "sectionTitle"))
                for entry, key, name in items:
                    row = QHBoxLayout()
                    switch = QCheckBox(name)
                    switch.setChecked(self.settings.value(key, entry["id"] == "tenzum", type=bool))
                    switch.toggled.connect(lambda checked, setting=key: self.team_dictionary_toggled(setting, checked))
                    row.addWidget(switch, 1)
                    count_label = "Записей" if title == "Персоны" else "Терминов"
                    row.addWidget(text_label(f'{count_label} — {len(entry["snapshot"]["terms"])}', "small", True))
                    layout.addLayout(row)
            layout.addStretch()
            self.team_glossary_rows.setWidget(body)
            self.team_glossary_rows.setFixedHeight(min(180, max(32, body.sizeHint().height())))
        self.team_glossary_rows.setVisible(bool(dictionaries))
        self.team_glossary_status.setVisible(not dictionaries)
        self.team_glossary_status.setText("Других командных словарей пока нет." if self.team.identity
                                          else "Войдите в команду, чтобы загрузить словари.")
        active = [entry for entry in dictionaries if self.settings.value(
            self.team_glossary_setting(entry["id"]), entry["id"] == "tenzum", type=bool,
        )]
        revision = max((entry["revision"] for entry in active), default=0)
        if it and self.default_glossary_enabled.isChecked():
            revision = max(revision, it["revision"])
        self.runtime.team_glossary = (revision, [term for entry in active for term in entry["snapshot"]["terms"]])

    def team_dictionary_toggled(self, key, checked):
        self.settings.setValue(key, checked)
        self.refresh_team_glossaries()

    def team_share_problem(self, message):
        self.detail_notice.setText(message)
        self.team.status = message
        self.team.changed.emit()

    def propose_term(self, *, entry=None):
        if not self.team.token:
            self.navigate(self.team_page)
            return
        selected = self.transcript.textCursor().selectedText().strip().replace("\u2029", " ")[:160]
        dialog, form, save, status = save_dialog(self, "Термин для словаря Тензум", "Отправить термин")
        term = QLineEdit(entry["term"] if entry else "")
        term.setMaxLength(160)
        variants = QLineEdit(", ".join(entry.get("variants", [])) if entry else selected)
        explanation = QLineEdit()
        explanation.setMaxLength(1000)
        source = QLineEdit()
        source.setMaxLength(500)
        exact = QCheckBox("Заменять только точные совпадения")
        exact.setChecked(bool(entry))
        form.addRow("Правильное написание", term)
        form.addRow("Варианты через запятую", variants)
        form.addRow("Пояснение", explanation)
        form.addRow("Ссылка на источник", source)
        form.addRow("", exact)
        identifier = uuid4()
        seen = None

        def submit():
            nonlocal identifier, seen
            if not self.team.token:
                status.setText("Войдите в команду и повторите.")
                return
            if not term.text().strip():
                status.setText("Укажите правильное написание.")
                return
            values = {"term": term.text().strip(), "variants": [value.strip() for value in variants.text().split(",")
                      if value.strip()], "description": explanation.text().strip(), "exact_only": exact.isChecked()}
            if source.text().strip():
                values["sources"] = [source.text().strip()]
            if seen is not None and seen != values:
                identifier = uuid4()
            seen = values
            save.setEnabled(False)
            status.setText("Отправляем…")

            def accepted(*_):
                dialog.accept()
                self.team_share_problem("Термин отправлен администратору.")

            def failed(message, code, payload):
                save.setEnabled(True)
                status.setText(message)
                if code == 401:
                    self.team.problem(message, code, payload)

            self.team.request("POST", "proposals", accepted, data={"kind": "term", "data": values},
                              token=self.team.token, headers={"Idempotency-Key": str(identifier)}, failed=failed)

        save.clicked.connect(submit)
        return dialog.exec()

    def team_voice_find(self, record):
        team = self.team
        document = self.history.speaker_document(record.id)
        if not team.token or not document or self.task is not None:
            self.team_share_problem("Для командных подсказок нужен доступ к серверу и готовая разметка.")
            return
        companies = team.directory["companies"]
        names = [f'{item["name"]} · {i + 1}' for i, item in enumerate(companies)]
        if not names:
            self.team_share_problem("В доступном каталоге нет компаний. Проверьте обновления.")
            return
        choice, ok = QInputDialog.getItem(self, "Подсказать имена", "Компания встречи", names, editable=False)
        if not ok:
            return
        company = companies[names.index(choice)]
        contacts = [item for item in team.directory["contacts"] if item["company_id"] == company["id"]]
        dialog = QDialog(self)
        dialog.setWindowTitle("Участники встречи")
        layout = QVBoxLayout(dialog)
        checklist = QListWidget()
        layout.addWidget(text_label("Dictator сравнит голоса с отмеченными контактами."))
        for contact in contacts:
            item = QListWidgetItem(contact["name"] + (f' · {contact["role"]}' if contact["role"] else ""))
            item.setCheckState(Qt.CheckState.Checked)
            checklist.addItem(item)
        layout.addWidget(checklist)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Сравнить голоса")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        ids = [contact["id"] for i, contact in enumerate(contacts)
               if checklist.item(i).checkState() == Qt.CheckState.Checked]
        if not 1 <= len(ids) <= 100:
            self.team_share_problem("Выберите от одного до ста контактов.")
            return
        epoch = team.epoch
        access = team.access

        def start_matches(samples):
            if self.task is not None or self.selected != record.id:
                return
            current = self.history.speaker_document(record.id)
            if not current or current["revision"] != document["revision"]:
                return
            groups = {}
            for sample in samples:
                key = "team/" + sample["contact_id"]
                metadata = groups.setdefault(key, {"id": key, "name": sample["name"], "vectors": [], "sample_ids": []})
                metadata["vectors"].append(sample["vector"])
                metadata["sample_ids"].append(sample["id"])
            if not groups:
                self.team_share_problem("Для выбранных контактов нет совместимых голосовых профилей.")
                return

            def work(task, progress):
                matches = self.runtime.voice_suggestions(record, self.history, document, task, progress, list(groups.values()))
                for match in matches.values():
                    match["team"] = {"company": company, "samples": groups[match["id"]]["sample_ids"]}
                return epoch, access, record.id, document["revision"], matches

            self.start("team_voice_find", work)

        def failed(message, status, value):
            team.problem(message, status, value)
            self.clear_team_matches()
            self.team_share_problem("Командные подсказки сейчас недоступны.")

        def cached(value, *_):
            if value["access_revision"] != team.access:
                team.check()
                self.team_share_problem("Права изменились. Повторите поиск после проверки.")
                return
            cache = team.cache.get("samples", private=True) or {}
            admitted = {item["id"]: item for item in value["samples"]}

            def retrieved(result, *_):
                if result["access_revision"] != team.access:
                    team.check()
                    return
                new = result["samples"]
                team.cache.put("samples", {
                    key: item for key, item in cache.items() if item["company_id"] != company["id"]
                } | {item["id"]: dict(item, company_id=company["id"]) for item in new}, private=True)
                start_matches(new)

            if all(identifier in cache for identifier in admitted):
                team.cache.put("samples", {identifier: item for identifier, item in cache.items()
                                           if item["company_id"] != company["id"]
                                           or item["contact_id"] not in ids or identifier in admitted}, private=True)
                start_matches([item | {"vector": cache[identifier]["vector"]} for identifier, item in admitted.items()])
            else:
                team.voice_access(company["id"], ids, EMBEDDING_VERSION, retrieved, fetch=True, failed=failed)

        team.voice_access(company["id"], ids, EMBEDDING_VERSION, cached, failed=failed)

    def clear_team_matches(self):
        for identifier, matches in list(self.voice_matches.items()):
            self.voice_matches[identifier] = {key: value for key, value in matches.items() if "team" not in value}
        if getattr(self, "voice_document", None):
            self.render_voice_text()

    def confirm_team_match(self, speaker, match, document, *, with_sample=False, index=None):
        record = self.records.get(self.selected)
        if not self.team.token or not record:
            self.clear_team_matches()
            self.team_share_problem("Подключитесь к серверу для подтверждения имени.")
            return

        def checked(value, *_):
            if self.selected != record.id or not self.voice_document or self.voice_document["revision"] != document["revision"]:
                return
            allowed = {item["id"] for item in value["samples"]}
            if value["access_revision"] != self.team.access or not set(match["team"]["samples"]).issubset(allowed):
                self.clear_team_matches()
                self.team.check()
                self.team_share_problem("Профиль обновлён или отозван. Повторите сравнение.")
                return
            if with_sample:
                if self.task is None:
                    self.remember_voice(speaker, index, suggestion=match)
                return
            updated = deepcopy(document)
            updated["names"][speaker] = match["name"]
            updated["plain"] = False
            self.store_voice_edit(updated, document, keep_undo=True)

        def failed(message, status, data):
            self.team.problem(message, status, data)
            self.clear_team_matches()
            self.team_share_problem("Не удалось проверить доступ к этому голосу.")

        self.team.voice_access(match["team"]["company"]["id"], [match["id"].split("/", 1)[1]],
                               EMBEDDING_VERSION, checked, failed=failed)

    def finish_team_voice(self, event, result):
        if event != "done":
            notice = "Обработка отменена." if event == "cancelled" else "Не удалось обработать голос."
            self.team_share_problem(notice)
            return notice
        epoch, access, identifier, revision, matches = result
        current = self.history.speaker_document(identifier)
        if (epoch != self.team.epoch or access != self.team.access or not self.team.token
                or not current or current["revision"] != revision):
            return "Права или разметка изменились. Повторите сравнение."
        self.voice_matches[identifier] = matches
        if self.selected == identifier:
            self.render_voice_text()
        notice = "Проверьте предложенные имена." if matches else "Уверенных совпадений нет."
        self.team_share_problem(notice)
        return notice
