"""Publish saved samples when their team contact is eligible."""

from uuid import UUID

from PySide6.QtCore import QObject, QTimer, Signal

from .speakers import EMBEDDING_VERSION


class VoiceSync(QObject):
    changed = Signal()

    def __init__(self, team, history, parent):
        super().__init__(parent)
        self.team = team
        self.history = history
        self.session = None
        self.contacts = {}
        self.active = False
        self.current = None
        self.refresh_requested = False
        self.timer = QTimer(self)
        self.timer.setInterval(60_000)
        self.timer.timeout.connect(self.tick)
        self.timer.start()
        team.changed.connect(self.session_changed)

    @property
    def scope(self):
        return self.team.scope(self.team.identity) if self.team.identity else ""

    @property
    def enabled(self):
        return bool(self.team.token and self.scope and self.team.state.get("voices_mode") == "approved")

    def session_changed(self):
        session = self.team.epoch, bool(self.team.token), self.team.state.get("voices_mode")
        if self.session != session:
            self.session = session
            self.contacts = {}
            self.active = False
            self.current = None
            self.refresh_requested = False
            self.changed.emit()
            self.sync()

    def tick(self):
        if self.team.state.get("voices_mode") == "approved":
            self.team.check()
        self.sync()

    def sync(self):
        if not self.enabled:
            return
        if self.active:
            self.refresh_requested = True
            return
        scope, session = self.scope, self.session
        pending = [identifier for identifier, entry in self.history.voice_sync_states().items()
                   if entry["scope"] in ("", scope) and entry["status"] not in {"published", "revoked", "invalid"}]
        if not pending:
            return
        self.active = True
        self.changed.emit()
        entries = iter(pending)

        def finish():
            self.active = False
            self.current = None
            self.changed.emit()
            if self.refresh_requested:
                self.refresh_requested = False
                self.sync()

        def advance():
            if self.session != session:
                return
            for identifier in entries:
                sample = self.history.voice_sample(identifier)
                entry = self.history.voice_sync_states().get(identifier)
                if sample is None or entry is None:
                    continue
                contact_id, status = self.contact_for(sample, entry)
                self.history.set_voice_sync(identifier, scope, contact_id, status)
                if status == "queued":
                    self.current = identifier
                    publish(identifier, sample, contact_id)
                    return
            finish()

        def publish(identifier, sample, contact_id):
            def saved(value, *_):
                if value["id"] != str(UUID(identifier)) or value["contact_id"] != contact_id:
                    raise ValueError("Invalid voice receipt")
                self.history.set_voice_sync(identifier, scope, contact_id, "published")
                self.current = None
                self.changed.emit()
                self.team.check()
                advance()

            def failed(message, status, value):
                code = value.get("code") if isinstance(value, dict) else None
                state = {"voice_authorization": "waiting_consent", "voice_inactive": "revoked"}.get(code)
                state = state or {400: "invalid", 404: "waiting_contact", 409: "invalid"}.get(status, "error")
                self.history.set_voice_sync(identifier, scope, contact_id, state)
                self.current = None
                self.changed.emit()
                if status == 401:
                    self.team.problem(message, status, value)
                if state == "error":
                    finish()
                else:
                    advance()

            self.team.request("PUT", f"voices/samples/{UUID(identifier)}", saved, token=self.team.token, failed=failed,
                              data={"contact_id": contact_id, "model_version": sample["version"],
                                    "duration_ms": sum(end - start for _, start, end in sample["intervals"]),
                                    "vector": sample["vector"]})

        def load(value, *_):
            self.contacts = {entry["id"]: entry for entry in value["contacts"]}
            if value["enabled"]:
                advance()
            else:
                finish()

        def unavailable(message, status, value):
            if status == 401:
                self.team.problem(message, status, value)
            if self.session == session:
                finish()

        self.team.request("GET", "voices/publishing", load, token=self.team.token, failed=unavailable)

    def contact_for(self, sample, entry):
        identifier = entry["contact"]
        if sample["version"] != EMBEDDING_VERSION:
            return identifier, "invalid"
        if not identifier:
            name = sample["name"].casefold()
            matches = [item["id"] for item in self.contacts.values() if item["name"].casefold() == name]
            if len(matches) != 1:
                return None, "ambiguous" if matches else "waiting_contact"
            identifier = matches[0]
        contact = self.contacts.get(identifier)
        if contact is None:
            return identifier, "waiting_contact"
        return identifier, "queued" if contact["eligible"] else "waiting_consent"
