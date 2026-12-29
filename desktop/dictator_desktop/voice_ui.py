"""Controls for speaker attribution, playback and optional local profiles."""

from copy import deepcopy
import hashlib
import json
from html import escape
from pathlib import Path
import sqlite3

from PySide6.QtCore import QSignalBlocker, QUrl
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QInputDialog, QLineEdit,
    QMenu, QMessageBox, QVBoxLayout,
)

from dictator_desktop.speakers import (
    MIN_SAMPLE_MS, SOURCE_LABELS, UNKNOWN, clean_intervals, clean_name, digest, export, label_for, sample_duration,
)
from dictator_desktop.team_ui import save_dialog, text_label
from dictator_desktop.ui import ACCENT, INK, MEDIA_FILTERS
from dictator_desktop.voice_excerpts import VoiceExcerpts


class VoiceControls:
    def update_voice_options(self):
        if self.settings_page is None:
            return
        enabled = self.voice_toggle.isChecked()
        remember = enabled and self.voice_profiles_toggle.isChecked()
        self.voice_mode.setEnabled(enabled)
        self.voice_profiles_toggle.setEnabled(enabled)
        self.runtime.voice_options = enabled, self.voice_mode.currentData(), remember
        self.settings.setValue("voices/enabled", enabled)
        self.settings.setValue("voices/mic", self.voice_mode.currentData())
        self.settings.setValue("voices/profiles", self.voice_profiles_toggle.isChecked())
        if not remember:
            self.voice_matches.clear()
        if self.selected in self.records and self.pages.currentWidget() is self.detail_page:
            self.display_transcript(self.records[self.selected])

    def set_voice_detail(self, record, have_text):
        old = self.voice_document
        self.voice_document = self.history.speaker_document(record.id) if have_text else None
        if not old or not self.voice_document or old["revision"] != self.voice_document["revision"]:
            self.voice_undo = None
        document = self.voice_document
        if document and self.transcript_text != export(document).decode("utf-8-sig").replace("\r\n", "\n"):
            document = self.voice_document = None
            self.detail_notice.setText("TXT изменён вне приложения. Для новой разметки выберите обработку заново.")
        self.voice_toolbar.setVisible(document is not None)
        self.voice_reprocess.setVisible(self.settings_page is not None and have_text)
        self.voice_reprocess.setEnabled(self.task is None and self.ready)
        if not document:
            return
        if document["warning"]:
            self.detail_notice.setText(document["warning"])
        selected = self.voice_filter.currentData()
        self.voice_filter.blockSignals(True)
        self.voice_filter.clear()
        self.voice_filter.addItem(f"Все реплики · {sum(not r.get('echo') for r in document['rows'])}", "")
        counts = {}
        for row in document["rows"]:
            if not row.get("echo"):
                voice = row["speaker"]
                counts[voice] = counts.get(voice, 0) + 1
        for voice, count in counts.items():
            name = label_for(document, voice)
            if name in [label_for(document, other) for other in counts if other != voice]:
                name += f" ({document['labels'][voice]})"
            self.voice_filter.addItem(f"{name} · {count}", voice)
        self.voice_filter.setCurrentIndex(max(0, self.voice_filter.findData(selected)))
        self.voice_filter.blockSignals(False)
        self.voice_echo.setVisible(any(row.get("echo") for row in document["rows"]))
        self.render_voice_text()

    def render_voice_text(self):
        if not self.voice_document:
            return
        document = self.voice_document
        match_list = self.voice_matches.get(self.selected, {})
        filt = self.voice_filter.currentData()
        paragraphs = []
        offered = set()
        for index, row in enumerate(document["rows"]):
            voice = row["speaker"]
            if filt and voice != filt or row.get("echo") and not self.voice_echo.isChecked():
                continue
            t = row["start"] // 1000
            name = escape(label_for(document, voice))
            time = f"{t // 3600:02}:{t // 60 % 60:02}:{t % 60:02}"
            extra = " · эхо" if row.get("echo") else ""
            if voice in match_list and voice not in document["names"] and voice not in offered:
                extra += " · возможно, " + escape(match_list[voice]["name"])
                if match_list[voice].get("team"):
                    extra += " · " + escape(match_list[voice]["team"]["company"]["name"])
                offered.add(voice)
            paragraphs.append(
                f'<p style="margin-bottom: 12px"><a style="color: {ACCENT}" href="play/{index}">{time}</a>'
                f'&nbsp;&nbsp;<a style="color: {INK}" href="edit/{index}"><b>{name}</b></a>'
                f'<small>{extra}</small><br/><span style="white-space: pre-wrap">{escape(row["text"])}</span></p>'
            )
        y = self.transcript.verticalScrollBar().value()
        self.transcript.setHtml(f'<body style="color: {INK}; font-size: 15px">{"".join(paragraphs)}</body>')
        self.transcript.verticalScrollBar().setValue(y)
        self.voice_menu_button.setText("Участник" if filt else "Участники")
        self.voice_menu_button.setEnabled(self.voice_filter.count() > 1 and self.task is None)

    def transcript_link(self, url):
        if not self.voice_document:
            return
        action, _, index = url.toString().partition("/")
        if not index.isdigit() or int(index) >= len(self.voice_document["rows"]):
            return
        index = int(index)
        if action == "play":
            self.play_replica(index)
        elif action == "edit":
            self.voice_menu(self.voice_document["rows"][index]["speaker"], index)

    def stop_replica(self):
        self.playing = None
        if self.voice_player is not None:
            self.voice_player.stop()
            self.voice_player.setSource(QUrl())

    def play_replica(self, index):
        if self.voice_document:
            row = self.voice_document["rows"][index]
            self.play_excerpt(row["source"], max(0, row["start"] - 300), row["end"] + 300, index)

    def play_excerpt(self, role, start, end, key=None):
        record = self.records.get(self.selected)
        document = self.voice_document
        if not record or not document:
            return
        key = key if key is not None else (role, start, end)
        if self.playing and self.playing[:2] == (record.id, key):
            self.stop_replica()
            return
        if record.audio_name:
            sources = self.history.meeting_sources(record)
            source = sources.get(role, self.history.audio / record.audio_name)
        else:
            source = Path(document.get("video", ""))
        if not source.is_file():
            self.detail_notice.setText("Аудио недоступно. Укажите исходный файл через меню обработки.")
            return
        if self.voice_player is None:
            self.voice_player = QMediaPlayer(self)
            self.voice_output = QAudioOutput(self)
            self.voice_player.setAudioOutput(self.voice_output)
            self.voice_player.mediaStatusChanged.connect(self.replica_loaded)
            self.voice_player.positionChanged.connect(self.replica_position)
            self.voice_player.errorOccurred.connect(
                lambda _, __: self.detail_notice.setText("Не удалось воспроизвести этот источник."),
            )
        self.stop_replica()
        self.playing = record.id, key, start, end
        self.voice_player.setSource(QUrl.fromLocalFile(str(source)))

    def replica_loaded(self, status):
        if self.playing and status == QMediaPlayer.MediaStatus.LoadedMedia:
            if self.voice_player.audioTracks():
                self.voice_player.setActiveAudioTrack(0)
            self.voice_player.setPosition(self.playing[2])
            self.voice_player.play()

    def replica_position(self, position):
        if self.playing and position >= self.playing[3]:
            self.stop_replica()

    def voice_menu(self, speaker, index=None):
        document = self.voice_document
        if not document or self.task is not None:
            return
        position = self.voice_menu_button.mapToGlobal(self.voice_menu_button.rect().bottomLeft())
        matches = self.voice_matches.get(self.selected, {})
        if not speaker:
            people = QMenu(self)
            saved = self.history.sampled_speakers(self.selected)
            for i in range(1, self.voice_filter.count()):
                key = self.voice_filter.itemData(i)
                title = self.voice_filter.itemText(i)
                if key in saved:
                    title += " · образец добавлен"
                elif key in matches and key not in document["names"]:
                    title += f' · возможно, {matches[key]["name"]}'
                people.addAction(title.replace("&", "&&")).setData(key)
            choice = people.exec(position)
            people.deleteLater()
            if not choice:
                return
            speaker = choice.data()
        menu = QMenu(self)
        match = matches.get(speaker) if speaker not in document["names"] else None
        remember = menu.addAction("Подтвердить и добавить образец…") if speaker != UNKNOWN else None
        use_match = menu.addAction(f"Подтвердить только имя «{match['name']}»") if match else None
        reject = menu.addAction("Другой человек") if match else None
        rename = menu.addAction("Назвать участника") if speaker != UNKNOWN else None
        listen = menu.addAction("Прослушать участника")
        menu.addSeparator()
        move = menu.addAction("Сменить участника реплики") if index is not None else None
        merge = menu.addAction("Объединить участников") if speaker != UNKNOWN else None
        undo = menu.addAction("Отменить последнее изменение") if self.voice_undo else None
        action = menu.exec(position)
        menu.deleteLater()
        if action is None:
            return
        updated = deepcopy(document)
        invalidate = False
        if action == rename:
            value, ok = QInputDialog.getText(self, "Участник", "Имя. Пустое поле возвращает исходную подпись.",
                                             text=document["names"].get(speaker, ""))
            if not ok:
                return
            try:
                if value.strip():
                    updated["names"][speaker] = clean_name(value)
                else:
                    updated["names"].pop(speaker, None)
            except ValueError as error:
                self.detail_notice.setText(str(error))
                return
        elif action in (move, merge):
            target = self.choose_voice_target(updated, speaker, action == move)
            if target is None:
                return
            if action == move:
                updated["rows"][index]["speaker"] = target
            else:
                count = sum(row["speaker"] == speaker for row in document["rows"])
                if QMessageBox.question(self, "Объединение участников", f"Перенести реплики ({count})?") != YES:
                    return
                for row in updated["rows"]:
                    if row["speaker"] == speaker:
                        row["speaker"] = target
            invalidate = True
        elif action == undo:
            updated = self.voice_undo
            invalidate = True
        elif action == use_match:
            if match.get("team"):
                self.confirm_team_match(speaker, match, document)
                return
            updated["names"][speaker] = match["name"]
        elif action == reject:
            updated.setdefault("refused", {}).setdefault(speaker, []).append(match["id"])
        elif action == remember:
            if match and match.get("team"):
                self.confirm_team_match(speaker, match, document, with_sample=True, index=index)
            else:
                self.remember_voice(speaker, index, suggestion=match)
            return
        elif action == listen:
            intervals = clean_intervals(document, speaker)
            start = intervals[0][1] if intervals else None
            options = [(i, row) for i, row in enumerate(document["rows"])
                       if row["speaker"] == speaker and not row.get("echo")]
            if options:
                excerpt = options[0][0]
                if start is not None:
                    excerpt = next((i for i, row in options if row["start"] <= start < row["end"]), excerpt)
                self.play_replica(excerpt)
            return
        if action != undo and action != reject:
            updated["plain"] = False
        self.store_voice_edit(updated, document, invalidate, action != undo)

    def choose_voice_target(self, updated, speaker, allow_new):
        keys = list(dict.fromkeys(row["speaker"] for row in updated["rows"] if row["speaker"] != speaker))
        if allow_new and UNKNOWN not in keys:
            keys.append(UNKNOWN)
        choices = [f"{i + 1}. {label_for(updated, key)}" for i, key in enumerate(keys)]
        if allow_new:
            choices.append("Новый участник")
        if not choices:
            return None
        choice, ok = QInputDialog.getItem(self, "Участник", "Перенести реплики к участнику", choices, editable=False)
        if not ok:
            return None
        if choice == "Новый участник":
            key = f"manual-{len(updated['labels'])}"
            updated["labels"][key] = f"Участник {len(updated['labels'])}"
            return key
        return keys[choices.index(choice)]

    def store_voice_edit(self, updated, previous, invalidate=False, keep_undo=False):
        record = self.records[self.selected]
        if invalidate and self.history.has_samples(record.id) and QMessageBox.question(
            self, "Образцы голосов",
            "Правка разметки удалит сохранённые образцы из этой встречи. Продолжить?",
        ) != YES:
            return
        try:
            self.history.publish_speakers(record, updated, previous["revision"], invalidate_samples=invalidate)
        except (OSError, sqlite3.Error, ValueError) as error:
            self.detail_notice.setText(str(error))
            return
        if invalidate:
            self.voice_matches.pop(record.id, None)
        else:
            matches = self.voice_matches.get(record.id, {})
            for key in list(matches):
                if any(updated.get(field, {}).get(key) != previous.get(field, {}).get(key)
                       for field in ("names", "refused")):
                    matches.pop(key)
        self.display_transcript(record)
        self.voice_undo = previous if keep_undo else None
        self.queue_search()

    def voice_actions(self):
        record = self.records.get(self.selected)
        if not self.ready or self.task is not None or not record:
            return
        document = self.history.speaker_document(record.id)
        choices = ["Обработать заново"]
        if document:
            choices.append("Повторить разделение")
        if not record.audio_name:
            choices.append("Указать исходный файл")
        if self.runtime.voice_options[2] and self.voice_document and self.history.profiles():
            choices.append("Предложить знакомые имена")
        if self.team.token and self.voice_document and self.team.state.get("voices_mode") in {"test", "approved"}:
            choices.append("Подсказать имена · команда")
        choice, ok = QInputDialog.getItem(self, "Обработка стенограммы", "Действие", choices, editable=False)
        if not ok:
            return
        if choice == "Подсказать имена · команда":
            self.team_voice_find(record)
            return
        if choice == "Предложить знакомые имена":
            self.request_voice_matches(record)
            return
        relocated = None
        if not record.audio_name and (choice == "Указать исходный файл" or not document
                                      or not Path(document.get("video", "")).is_file()):
            name, _ = QFileDialog.getOpenFileName(self, "Укажите исходное аудио или видео", "", MEDIA_FILTERS)
            if not name:
                return
            relocated = Path(name)
        if choice == "Указать исходный файл" and document and relocated:
            self.start("voices_relink", lambda task, progress: self.runtime.relink_video(
                record, self.history, document, relocated, task, progress,
            ))
            return
        repeat = choice == "Повторить разделение"
        if repeat and document:
            terms_hash = hashlib.sha256(json.dumps(self.runtime.glossary_terms(), ensure_ascii=False).encode()).hexdigest()
            if terms_hash != document["glossary_checksum"] and QMessageBox.question(
                self, "Словари изменились", "К распознанным словам будут применены текущие словари. Продолжить?",
            ) != YES:
                return
        self.start("voices_preview", lambda task, progress: self.runtime.preview_speakers(
            record, self.history, task, progress, repeat, relocated,
        ))

    def show_voice_preview(self, result):
        from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QPlainTextEdit, QVBoxLayout

        dialog = QDialog(self)
        dialog.setWindowTitle("Новая версия стенограммы")
        dialog.resize(700, 500)
        layout = QVBoxLayout(dialog)
        notice = QLabel(
            "Замена сбросит ручные подписи и удалит образцы голосов из этой записи. "
            + (result.document["warning"] or "")
        )
        notice.setWordWrap(True)
        layout.addWidget(notice)
        text = QPlainTextEdit(export(result.document).decode("utf-8-sig"))
        text.setReadOnly(True)
        layout.addWidget(text)
        buttons = QDialogButtonBox()
        buttons.addButton("Заменить", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton("Оставить прежнюю", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        path = self.history.transcripts / result.record.transcript_name
        try:
            checksum = digest(path) if path.is_file() else None
            if checksum != result.checksum and QMessageBox.question(
                self, "TXT изменился", "Сохранить копию текущего TXT и заменить его?",
            ) != YES:
                return
            self.history.publish_speakers(result.record, result.document, result.revision,
                                          overwrite=checksum != result.checksum, invalidate_samples=True)
        except (OSError, sqlite3.Error, ValueError) as error:
            if "TXT изменён вне приложения" not in str(error) or QMessageBox.question(
                self, "TXT изменён вне приложения", "Сохранить копию текущего TXT и заменить его?",
            ) != YES:
                self.detail_notice.setText(str(error))
                return
            try:
                self.history.publish_speakers(result.record, result.document, result.revision,
                                              overwrite=True, invalidate_samples=True)
            except (OSError, sqlite3.Error, ValueError) as retry_error:
                self.detail_notice.setText(str(retry_error))
                return
        self.voice_matches.pop(result.record.id, None)
        self.load_history()
        if self.selected == result.record.id:
            self.display_transcript(result.record)

    def add_voice_sample(self, *, profile_id=None, contact_id=None):
        if self.task is not None:
            return
        scope = self.voice_sync.scope
        contact = next((c for c in self.team.directory["contacts"] if c["id"] == contact_id), None)
        profile = next((p for p in self.history.profiles(compatible_only=False) if p["id"] == profile_id), None)
        if contact_id and (not contact or not self.voice_sync.enabled):
            QMessageBox.information(self, "Добавить образец", "Подключитесь к команде и обновите справочник.")
            return
        if not profile and not contact:
            return
        name = (profile or contact)["name"]
        dialog, form, next_button, status = save_dialog(self, "Добавить образец", "Выбрать фрагменты")
        dialog.resize(550, 240)
        form.addRow("Голос", text_label(name, "sectionTitle"))
        recording, person = QComboBox(), QComboBox()
        for field, title in ((recording, "Запись"), (person, "Участник")):
            field.setAccessibleName(title)
            field.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            form.addRow(title, field)
        for key in self.history.speaker_record_ids():
            if key in self.records:
                recording.addItem(self.records[key].source_name, key)
        if not recording.count():
            dialog.deleteLater()
            QMessageBox.information(self, "Добавить образец", "Откройте запись в истории и разделите речь по участникам.")
            return

        def participants():
            document = self.history.speaker_document(recording.currentData())
            person.clear()
            person.addItem("Выберите участника", None)
            matching = []
            if document:
                speakers = {}
                for row in document["rows"]:
                    if not row.get("echo") and row["speaker"] != UNKNOWN:
                        speakers.setdefault(row["speaker"], set()).add(row["source"])
                for key, sources in speakers.items():
                    title = label_for(document, key)
                    tracks = " + ".join(SOURCE_LABELS[source] for source in sorted(sources))
                    if key in document["names"]:
                        if title.casefold() == name.casefold():
                            matching.append(person.count())
                        if document["labels"][key] not in SOURCE_LABELS.values():
                            title += f' · {document["labels"][key]}'
                    if title != tracks:
                        title += f" · {tracks}"
                    person.addItem(title, (key, document["revision"]))
            if len(matching) == 1:
                person.setCurrentIndex(matching[0])
            status.setText("Проверьте участника и прослушайте фрагменты перед сохранением."
                           if person.count() > 1 else "В этой записи нет размеченных участников.")

        person.currentIndexChanged.connect(lambda _: next_button.setEnabled(bool(person.currentData())))
        recording.currentIndexChanged.connect(participants)
        participants()
        next_button.clicked.connect(dialog.accept)
        accepted = dialog.exec()
        dialog.deleteLater()
        if not accepted or not person.currentData():
            return
        if scope != self.voice_sync.scope or self.task is not None:
            QMessageBox.information(self, "Добавить образец", "Состояние приложения изменилось. Повторите выбор.")
            return
        speaker, revision = person.currentData()
        self.open_record(recording.currentData())
        if self.selected != recording.currentData() or not self.voice_document or self.voice_document["revision"] != revision:
            self.detail_notice.setText("Разметка недоступна или изменилась. Проверьте стенограмму.")
            return
        self.voice_filter.setCurrentIndex(self.voice_filter.findData(speaker))
        self.remember_voice(speaker, profile_id=profile_id, contact_id=contact_id)

    def remember_voice(self, speaker, index=None, *, profile_id=None, contact_id=None, suggestion=None):
        record, document = self.records[self.selected], self.voice_document
        intervals = clean_intervals(document, speaker, limit_ms=None)
        duration = sample_duration(intervals)
        if duration < MIN_SAMPLE_MS:
            seconds = f"{duration / 1000:g}".replace(".", ",")
            self.detail_notice.setText(
                f"За всю запись у участника «{label_for(document, speaker)}» {seconds} с чистой речи. "
                "Нужно 8 с в сумме. Проверьте, все ли его реплики подписаны верно."
            )
            return

        scope = self.voice_sync.scope
        directory = self.team.directory
        contacts = {item["id"]: item for item in directory["contacts"]} if self.voice_sync.enabled else {}
        profiles = {p["id"]: p for p in self.history.profiles(compatible_only=False)}
        fixed_profile, fixed_contact = bool(profile_id), bool(contact_id)
        confirm = not (fixed_profile or fixed_contact)
        if suggestion:
            if suggestion.get("team"):
                contact_id = suggestion["id"].split("/", 1)[1]
            else:
                profile_id = suggestion["id"]
        if (contact_id and contact_id not in contacts) or (profile_id and profile_id not in profiles):
            self.detail_notice.setText("Профиль или контакт недоступен. Повторите выбор.")
            return
        states = self.history.voice_sync_states()
        links = {}
        for key, item in profiles.items():
            linked = {states[s]["contact"] for s, _ in item["samples"] if s in states
                      and states[s]["scope"] == scope and states[s]["contact"] in contacts}
            if len(linked) == 1:
                links[key] = linked.pop()
        speaker_name = document["names"].get(speaker, "")
        if not profile_id and not contact_id and speaker_name:
            matching = [key for key, p in profiles.items() if p["name"].casefold() == speaker_name.casefold()]
            if len(matching) == 1:
                profile_id = matching[0]
            elif not matching:
                matching = [key for key, c in contacts.items() if c["name"].casefold() == speaker_name.casefold()]
                if len(matching) == 1:
                    contact_id = matching[0]
        if contact_id:
            matching = [key for key, linked in links.items() if linked == contact_id]
            if len(matching) == 1:
                profile_id = matching[0]
        elif profile_id:
            contact_id = links.get(profile_id)

        dialog = QDialog(self)
        dialog.setWindowTitle("Подтвердить участника" if confirm else "Добавить образец")
        dialog.resize(660, 540)
        layout = QVBoxLayout(dialog)
        title = label_for(document, speaker)
        layout.addWidget(text_label(f"{title} · фрагменты за всю запись", "sectionTitle"))
        form = QFormLayout()
        profile = QComboBox()
        profile.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        profile.setAccessibleName("Профиль голоса")
        profile.addItem("Создать голос", None)
        for item in profiles.values():
            profile.addItem(f'{item["name"]} · образцов {len(item["samples"])}', item["id"])
        profile.setCurrentIndex(max(0, profile.findData(profile_id)))
        profile.setEnabled(not fixed_profile)
        name = QLineEdit(speaker_name)
        name.setPlaceholderText("Имя участника")
        form.addRow("Профиль", profile)
        form.addRow("Имя", name)
        contact = QComboBox()
        if contacts:
            companies = {item["id"]: item["name"] for item in directory["companies"]}
            contact.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            contact.setAccessibleName("Контакт в справочнике")
            contact.addItem("Подобрать по имени", None)
            for item in sorted(contacts.values(), key=lambda row: row["name"].casefold()):
                company = companies.get(item["company_id"], "")
                contact.addItem(f'{item["name"]} · {company}', item["id"])
            form.addRow("Контакт", contact)
            contact.setCurrentIndex(max(0, contact.findData(contact_id)))
            contact.setEnabled(not fixed_contact)
        layout.addLayout(form)
        excerpts = VoiceExcerpts(document, speaker, intervals, index)
        excerpts.preview.connect(self.play_excerpt)
        layout.addWidget(excerpts, 1)
        destination = text_label(muted=True)
        layout.addWidget(destination)
        error = text_label(muted=True)
        layout.addWidget(error)
        buttons = QDialogButtonBox()
        save = buttons.addButton("Подтвердить и добавить образец" if confirm else "Добавить образец",
                                 QDialogButtonBox.ButtonRole.AcceptRole)
        cancel = buttons.addButton("Отмена", QDialogButtonBox.ButtonRole.RejectRole)
        save.setObjectName("primary")
        layout.addWidget(buttons)
        selection = None

        def update_selection():
            save.setEnabled(excerpts.valid)
            error.clear()

        def update_target():
            existing = profile.currentData() is not None
            form.setRowVisible(name, not existing and not contact.currentData())
            hint = "Имя появится у всех реплик участника. " if confirm else ""
            if existing or fixed_contact:
                hint += "Предыдущие образцы сохранятся. "
            if contact.currentData():
                hint += "Команда получит признаки голоса. Аудио останется на компьютере."
            else:
                hint += "При синхронизации с командой признаки голоса отправятся на сервер, если имя совпадёт с одним контактом."
            destination.setText(hint)
            error.clear()

        def select_profile():
            if contacts and not fixed_contact:
                with QSignalBlocker(contact):
                    contact.setCurrentIndex(max(0, contact.findData(links.get(profile.currentData()))))
            update_target()

        def select_contact():
            linked = [key for key, value in links.items() if value == contact.currentData()]
            if not fixed_profile:
                with QSignalBlocker(profile):
                    if len(linked) == 1:
                        profile.setCurrentIndex(profile.findData(linked[0]))
                    elif profile.currentData() in links:
                        profile.setCurrentIndex(0)
            update_target()

        profile.currentIndexChanged.connect(select_profile)
        contact.currentIndexChanged.connect(select_contact)
        excerpts.changed.connect(update_selection)
        update_selection()
        update_target()

        def accept():
            nonlocal selection
            selected = excerpts.selected
            try:
                if not excerpts.valid:
                    raise ValueError("Выберите от 8 до 30 секунд речи.")
                profile_id = profile.currentData()
                contact_id = contact.currentData()
                if scope != self.voice_sync.scope:
                    raise ValueError("Учётная запись изменилась. Откройте окно заново.")
                if contact_id and (not self.voice_sync.enabled
                                   or contacts[contact_id] not in self.team.directory["contacts"]):
                    raise ValueError("Контакт изменился или недоступен. Откройте окно заново.")
                if profile_id in links and contact_id != links[profile_id]:
                    raise ValueError("Профиль связан с другим контактом. Проверьте выбор профиля и контакта.")
                display_name = profiles[profile_id]["name"] if profile_id else name.text()
                participant = clean_name(contacts[contact_id]["name"] if contact_id else display_name)
                selection = profile_id, display_name if profile_id else participant, selected, contact_id, participant
            except ValueError as problem:
                error.setText(str(problem))
                return
            dialog.accept()

        save.clicked.connect(accept)
        cancel.clicked.connect(dialog.reject)
        dialog.exec()
        dialog.deleteLater()
        self.stop_replica()
        if not selection:
            return
        profile_id, display_name, selected, contact_id, participant = selection

        def work(task, progress):
            vectors, excerpts = self.runtime.speaker_vectors(
                record, self.history, document, [speaker], task, progress, {speaker: selected},
            )
            if speaker not in vectors:
                raise ValueError("Не удалось извлечь 8 секунд речи. Проверьте доступность исходной аудиодорожки.")
            task.check()
            self.history.save_sample(record, document["revision"], speaker, profile_id, display_name,
                                     vectors[speaker], excerpts[speaker], sync_scope=scope, contact=contact_id,
                                     confirm_as=participant if confirm else None)
            return record.id, speaker, confirm

        self.start("voices_sample", work)

    def request_voice_matches(self, record):
        document = self.history.speaker_document(record.id)
        if (not document or not document["turns"] or not self.runtime.voice_options[2]
                or not self.history.profiles()):
            return
        self.start("voices_matches", lambda task, progress: (
            record.id, document["revision"],
            self.runtime.voice_suggestions(record, self.history, document, task, progress),
        ))

YES = QMessageBox.StandardButton.Yes
