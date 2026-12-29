"""The team connection, independent of recording and recognition tasks."""

import json
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from PySide6.QtCore import QByteArray, QObject, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkRequest

from .glossary import parse_glossary

GROUPS = ("companies", "contacts", "profiles")
MAX_REPLY = 8 * 1024 * 1024


def server_address(value):
    parsed = urlsplit(value.strip().rstrip("/"))
    if (not parsed.hostname or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment
            or parsed.scheme not in {"https", "http"}
            or (parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"})):
        raise ValueError("Введите адрес HTTPS без пути. Локальный стенд допускает HTTP.")
    if parsed.port == 0:
        raise ValueError("Укажите допустимый номер порта.")
    return parsed.geturl()


def secure_backend():
    import sys

    if sys.platform == "win32":
        from keyring.backends.Windows import WinVaultKeyring
        return WinVaultKeyring()
    if sys.platform == "darwin":
        from keyring.backends.macOS import Keyring
        return Keyring()
    from keyring.backends.SecretService import Keyring
    return Keyring()


class TeamCache:
    def __init__(self, path: Path):
        self.path = path
        self.private_memory = {}
        self.cipher = None
        self.secure_failed = False
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, payload BLOB NOT NULL)")

    def get(self, key, *, private=False):
        if private and key in self.private_memory:
            return self.private_memory[key]
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT payload FROM cache WHERE key = ?", (key,)).fetchone()
        if row is None or (private and self.cipher is None):
            return None
        from cryptography.fernet import InvalidToken
        try:
            return json.loads(self.cipher.decrypt(row[0]) if private else row[0])
        except (ValueError, InvalidToken):
            return None

    def put(self, key, value, *, private=False):
        if private and self.cipher is None:
            self.private_memory[key] = value
            return
        payload = json.dumps(value, ensure_ascii=False).encode()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT OR REPLACE INTO cache VALUES (?, ?)",
                       (key, self.cipher.encrypt(payload) if private else payload))

    def remove(self, *keys):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executemany("DELETE FROM cache WHERE key = ?", [(k,) for k in keys])
        for key in keys:
            self.private_memory.pop(key, None)

    def clear(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM cache")
        self.private_memory.clear()
        self.cipher = None

    def secret(self, scope, new_token=None):
        from cryptography.fernet import Fernet

        try:
            backend = secure_backend()
            stored = json.loads(backend.get_password("Dictator Team", scope) or "{}")
            if new_token is not None:
                stored = {"token": new_token, "key": stored.get("key") or Fernet.generate_key().decode()}
                backend.set_password("Dictator Team", scope, json.dumps(stored))
            self.cipher = Fernet(stored["key"].encode()) if stored.get("key") else None
            self.secure_failed = self.cipher is None
            return stored.get("token")
        except Exception:
            # A locked or unavailable OS key store may still use the in-memory session.
            self.secure_failed = True
            return new_token

    def forget_secret(self, scope):
        try:
            secure_backend().delete_password("Dictator Team", scope)
        except Exception:
            pass


class TeamClient(QObject):
    changed = Signal()
    rejected = Signal(str)
    revoked = Signal()

    def __init__(self, directory, parent):
        super().__init__(parent)
        self.network = QNetworkAccessManager(self)
        self.cache = TeamCache(directory / "team.sqlite3")
        self.identity = self.cache.get("identity") or {}
        self.state = {}
        self.etag = ""
        self.base = self.identity.get("server", "")
        self.token = None
        self.epoch = 0
        self.busy = False
        self.error = ""
        self.checked = (self.cache.get("checked") or {}).get("at", "")
        self.access = self.identity.get("access_revision")
        self.replies = set()
        self.status = ""
        self.browser_login = None
        self.browser_timer = QTimer(self)
        self.browser_timer.setSingleShot(True)
        self.browser_timer.timeout.connect(self.poll_browser)

    @staticmethod
    def scope(identity):
        return json.dumps([identity["server"], identity["team_id"], identity["user_id"]])

    def startup(self):
        if self.identity:
            self.token = self.cache.secret(self.scope(self.identity))
            if self.token:
                self.check()
            else:
                self.status = "Войдите для проверки обновлений."
                self.changed.emit()

    def request(self, method, path, callback, *, data=None, token=None, base=None, headers=None, failed=None):
        request = QNetworkRequest(QUrl((base or self.base) + "/api/v1/" + path))
        request.setTransferTimeout(10_000)
        request.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                             QNetworkRequest.RedirectPolicy.ManualRedirectPolicy)
        request.setRawHeader(b"Accept", b"application/json")
        if token:
            request.setRawHeader(b"Authorization", f"Token {token}".encode())
        for name, value in (headers or {}).items():
            request.setRawHeader(name.encode(), str(value).encode())
        payload = QByteArray()
        if data is not None:
            request.setRawHeader(b"Content-Type", b"application/json")
            payload = QByteArray(json.dumps(data, ensure_ascii=False, allow_nan=False).encode())
        reply = self.network.sendCustomRequest(request, method.encode(), payload)
        self.replies.add(reply)
        epoch = self.epoch
        reply.downloadProgress.connect(lambda received, _: reply.abort() if received > MAX_REPLY else None)

        def finish():
            self.replies.discard(reply)
            status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute) or 0
            raw = bytes(reply.readAll())
            tag = bytes(reply.rawHeader("ETag")).decode("ascii", "ignore")
            reply.deleteLater()
            if epoch != self.epoch:
                return
            parsed = len(raw) <= MAX_REPLY
            try:
                value = json.loads(raw) if raw and parsed else {}
            except ValueError:
                value, parsed = {}, False
            if status in {200, 201, 204, 304} and parsed:
                try:
                    if not isinstance(value, dict):
                        raise ValueError("Expected a JSON object")
                    callback(value, status, tag)
                except (KeyError, TypeError, ValueError, sqlite3.Error):
                    (failed or self.problem)("Ответ сервера не соответствует формату Dictator.", status, {})
            else:
                message = value.get("detail", "") if isinstance(value, dict) else ""
                if status < 400 or not isinstance(message, str) or not message:
                    message = "Сервер недоступен. Проверьте адрес и подключение."
                (failed or self.problem)(message[:400], status, value)

        reply.finished.connect(finish)

    def problem(self, message, status, value):
        self.busy = False
        self.status = message
        self.error = message
        if status == 401 and self.identity:
            # Expired sessions preserve the offline dictionary. An explicit revocation
            # carries a separate server error code.
            self.token = None
            expiry = self.identity.get("expiry")
            unexpired = bool(expiry and datetime.fromisoformat(expiry) > datetime.now().astimezone())
            if (isinstance(value, dict) and value.get("code") == "session_revoked") or unexpired:
                self.clear_team()
                self.status = "Доступ к команде отозван."
            else:
                self.cache.remove("directory", "samples")
                self.access = None
                self.revoked.emit()
                self.status = "Войдите для проверки обновлений."
        self.changed.emit()

    def clear_team(self):
        self.browser_timer.stop()
        self.browser_login = None
        self.epoch += 1
        self.busy = False
        for reply in list(self.replies):
            reply.abort()
        if self.identity:
            self.cache.forget_secret(self.scope(self.identity))
        self.cache.clear()
        self.identity, self.state = {}, {}
        self.token, self.access, self.etag, self.checked = None, None, "", ""
        self.revoked.emit()

    def login(self, base, user, password, device, change_required):
        base = server_address(base)
        self.busy = True
        self.error = ""
        self.status = "Выполняется вход…"
        self.changed.emit()
        form = {"username": user, "password": password, "device": device}

        def logged(value, *_):
            if value.get("password_change"):
                self.busy = False
                change_required(base, form)
                return
            self.accept_login(base, value)

        self.request("POST", "sessions", logged, data=form, base=base)

    def accept_login(self, base, value):
        token = value["token"]

        def accepted(state, *_):
            identity = {key: state[key] for key in ("team_id", "user_id", "username", "access_revision")}
            identity["server"] = base
            identity["expiry"] = value["expiry"]
            changed = not self.identity or self.scope(self.identity) != self.scope(identity)
            if self.identity and changed:
                self.clear_team()
            self.base, self.token = base, token
            self.cache.secret(self.scope(identity), token)
            self.identity = identity
            self.cache.put("identity", identity)
            self.accept_state(state)
            self.busy = False
            self.changed.emit()
            if changed or self.glossary_update_needed or (self.glossary_catalog is None and self.cache.get("glossary") is None):
                self.update()
            elif state["directory"]["revision"] != self.directory["revision"]:
                self.refresh_directory()

        self.request("GET", "state", accepted, base=base, token=token)

    def start_browser(self, base, device):
        if self.busy or self.token:
            return
        base = server_address(base)
        self.busy, self.error = True, ""
        self.status = "Подключаемся к серверу…"
        self.browser_login = {"base": base}
        self.changed.emit()

        def opened(data, *_):
            browser = UUID(str(data["browser"]))
            if not (re.fullmatch(r"[0-9]{6}", data["code"]) and re.fullmatch(r"[a-zA-Z0-9_-]{43}", data["secret"])):
                raise ValueError("Invalid browser session")
            ttl = data["expires_in"]
            if type(ttl) is not int or ttl <= 0:
                raise ValueError("Invalid browser session lifetime")
            ttl = min(300, ttl)
            self.browser_login.update(code=data["code"], secret=data["secret"], deadline=time.monotonic() + ttl)
            # Never open an arbitrary URL supplied in a server response.
            if not QDesktopServices.openUrl(QUrl(f"{base}/auth/yandex/{browser}/")):
                self.cancel_browser("Не удалось открыть браузер. Проверьте браузер по умолчанию.")
                return
            self.status = "Сверьте код в браузере и подтвердите вход."
            self.browser_timer.start(2000)
            self.changed.emit()

        self.request("POST", "sessions/yandex", opened, base=base, data={"device": device},
                     failed=self.browser_failure)

    def browser_failure(self, message, status, value):
        self.browser_timer.stop()
        self.browser_login = None
        self.busy = False
        if status in {404, 405}:
            message = "Этот сервер пока не поддерживает Яндекс ID. Используйте пароль."
        self.error = self.status = message
        self.changed.emit()

    def cancel_browser(self, message="Вход отменён."):
        login = self.browser_login
        if not login:
            return
        self.browser_timer.stop()
        self.epoch += 1
        self.browser_login = None
        self.busy = False
        self.status = message
        if login.get("secret"):
            self.request("POST", "sessions/yandex/poll", lambda *_: None, base=login["base"],
                         data={"secret": login["secret"], "cancel": True}, failed=lambda *_: None)
        self.changed.emit()

    def poll_browser(self):
        login = self.browser_login
        if not login:
            return
        if time.monotonic() >= login["deadline"]:
            self.cancel_browser("Время ожидания истекло. Начните вход заново.")
            return

        def result(data, status, _):
            if status == 200 and data.get("pending") is True:
                self.browser_timer.start(2000)
                return
            if status != 201:
                raise ValueError("Missing session")
            self.browser_login = None
            self.accept_login(login["base"], data)
            self.changed.emit()

        self.request("POST", "sessions/yandex/poll", result, base=login["base"],
                     data={"secret": login["secret"]}, failed=self.browser_failure)

    def change_password(self, base, form, new_password, relogin):
        self.request("POST", "password/change", lambda *_: relogin(new_password),
                     data=dict(form, new_password=new_password), base=base)

    @property
    def glossary(self):
        catalog = self.glossary_catalog
        if catalog is not None:
            return next((row for row in catalog["glossaries"] if row["id"] == "tenzum"),
                        {"revision": 0, "snapshot": {"terms": []}})
        return self.cache.get("glossary") or {"revision": 0, "snapshot": {"terms": []}}

    @property
    def glossary_catalog(self):
        return self.cache.get("glossary_catalog") if not self.state or "glossary_catalog" in self.state else None

    @property
    def glossaries(self):
        catalog = self.glossary_catalog
        if catalog is not None:
            return catalog["glossaries"]
        legacy = self.glossary
        return [dict(legacy, id="tenzum", name=legacy["snapshot"].get("name", "Тензум"))] if legacy["revision"] else []

    @property
    def glossary_update_needed(self):
        if "glossary_catalog" in self.state:
            catalog = self.glossary_catalog
            return catalog is None or catalog["revision"] != self.state["glossary_catalog"]
        return bool(self.state and self.state["glossary"]["revision"] != self.glossary["revision"])

    @property
    def directory(self):
        return self.cache.get("directory", private=True) or {"revision": 0, **{key: [] for key in GROUPS}}

    @property
    def updates(self):
        return bool(self.state and (
            self.glossary_update_needed
            or self.state["directory"]["revision"] != self.directory["revision"]
        ))

    def accept_state(self, value):
        if self.identity["team_id"] != value["team_id"] or self.identity["user_id"] != value["user_id"]:
            self.clear_team()
            raise ValueError("Server identity changed.")
        changed = self.access is not None and value["access_revision"] != self.access
        self.state, self.access = value, value["access_revision"]
        self.identity["access_revision"] = self.access
        self.cache.put("identity", self.identity)
        self.checked = datetime.now().astimezone().isoformat(timespec="minutes")
        self.cache.put("checked", {"at": self.checked})
        if changed:
            self.cache.remove("directory", "samples")
            self.etag = ""
            self.revoked.emit()
            self.refresh_directory()
        self.status = "Есть обновления Тензум." if self.updates else "Данные команды актуальны."
        self.error = ""

    def check(self):
        if not self.token or self.busy:
            return
        self.busy = True
        self.changed.emit()

        def apply(value, status, tag):
            if status != 304:
                self.accept_state(value)
                self.etag = tag
            else:
                self.checked = datetime.now().astimezone().isoformat(timespec="minutes")
                self.cache.put("checked", {"at": self.checked})
                self.status = "Есть обновления Тензум." if self.updates else "Данные команды актуальны."
                self.error = ""
            self.busy = False
            self.changed.emit()
            if self.state.get("voices_mode") == "approved" and self.state["directory"]["revision"] != self.directory["revision"]:
                self.refresh_directory()

        url = f'state?glossary={self.glossary["revision"]}&directory={self.directory["revision"]}'
        if self.access is not None:
            url += f"&access={self.access}"
        self.request("GET", url, apply, token=self.token,
                     headers={"If-None-Match": self.etag} if self.etag else None)

    def update(self):
        if not self.token or self.busy:
            return
        self.busy = True
        self.changed.emit()

        def finish():
            self.etag = ""
            self.refresh_directory(self.update_finished)

        def glossary_downloaded(value, *_):
            self.validate_glossary(value)
            value["updated"] = datetime.now().astimezone().strftime("%d.%m.%Y %H:%M")
            self.cache.put("glossary", value)
            finish()

        if "glossary_catalog" in self.state:
            self.download_glossary_catalog(finish)
        else:
            self.request("GET", "glossary", glossary_downloaded, token=self.token)

    @staticmethod
    def validate_glossary(value):
        snapshot = value["snapshot"]
        if snapshot.get("version") != 1 or not isinstance(snapshot.get("terms"), list):
            raise ValueError("Invalid glossary")
        if snapshot["terms"]:
            parse_glossary(json.dumps(snapshot, ensure_ascii=False).encode())
        if type(value["revision"]) is not int or value["revision"] < 0:
            raise ValueError("Invalid glossary revision")

    def download_glossary_catalog(self, finished):
        cached = {item["id"]: item for item in self.glossaries}

        def catalog_received(value, *_):
            revision = value["revision"]
            if type(revision) is not int or revision < 0 or not isinstance(value["glossaries"], list):
                raise ValueError("Invalid glossary catalog")
            entries = value["glossaries"]
            seen = set()
            for item in entries:
                key = item["id"]
                if (not re.fullmatch(r"[a-z0-9-]{1,40}", key) or key in seen or not isinstance(item["name"], str)
                        or type(item["revision"]) is not int or not 0 < item["revision"] <= revision
                        or type(item["term_count"]) is not int or not 0 <= item["term_count"] <= 10_000):
                    raise ValueError("Invalid glossary catalog item")
                seen.add(key)
            remaining = iter(entries)
            downloaded = []

            def advance():
                for item in remaining:
                    key, version = item["id"], item["revision"]
                    prior = cached.get(key)
                    if prior and prior["revision"] == version and prior["name"] == item["name"]:
                        downloaded.append(prior)
                        continue

                    def received(data, *_):
                        self.validate_glossary(data)
                        snapshot = data["snapshot"]
                        if (data["revision"] != version or snapshot["name"] != item["name"]
                                or len(snapshot["terms"]) != item["term_count"]):
                            raise ValueError("Invalid glossary catalog snapshot")
                        downloaded.append(dict(item, snapshot=snapshot))
                        advance()

                    self.request("GET", f"glossaries/{key}/{version}", received, token=self.token)
                    return
                self.cache.put("glossary_catalog", {"revision": revision, "glossaries": downloaded})
                finished()

            advance()

        self.request("GET", "glossaries", catalog_received, token=self.token)

    def refresh_directory(self, done=None):
        current = self.directory
        url = "directory"
        if current.get("access_revision") is not None:
            url += f'?since={current["revision"]}&access={current["access_revision"]}'

        def apply(value, *_):
            if value.get("access_revision") != self.access:
                self.cache.remove("directory", "samples")
                self.revoked.emit()
                self.busy = False
                self.etag = ""
                self.check()
                return
            if not value["full"] and (
                value["from_revision"] != current["revision"] or self.directory["revision"] != current["revision"]
            ):
                self.busy = False
                self.changed.emit()
                return
            new = {"revision": value["to_revision"], "access_revision": self.access}
            for key in GROUPS:
                items = {} if value["full"] else {row["id"]: row for row in current[key]}
                for identifier in value["deleted_ids"][key]:
                    items.pop(identifier, None)
                items.update({row["id"]: row for row in value["upserts"][key]})
                new[key] = list(items.values())
            self.cache.put("directory", new, private=True)
            if done:
                done()
            else:
                self.changed.emit()

        if self.token:
            self.request("GET", url, apply, token=self.token)

    def update_finished(self):
        self.busy = False
        self.status = "Обновление применено."
        self.error = ""
        self.changed.emit()
        self.check()

    def logout(self):
        token, base = self.token, self.base
        self.clear_team()
        if token:
            self.request("DELETE", "sessions/current", lambda *_: None, token=token, base=base,
                         failed=lambda *_: None)
        self.status = "Вы вышли из команды."
        self.changed.emit()

    def drafts(self):
        return self.cache.get("drafts", private=True) or {}

    def draft(self, kind, data, local=None, *, proposal=None):
        identifier = str(uuid4())
        drafts = self.drafts()
        drafts[identifier] = {"kind": kind, "data": data, "local": local, "proposal": proposal}
        self.cache.put("drafts", drafts, private=True)
        return identifier

    def remove_draft(self, identifier):
        drafts = self.drafts()
        if drafts.pop(identifier, None) is not None:
            self.cache.put("drafts", drafts, private=True)

    def submit(self, identifier, payload, callback):
        draft = self.drafts()[identifier]
        proposal = draft.get("proposal")
        endpoint = f"proposals/{proposal['id']}/resubmit" if proposal else "proposals"
        data = payload if proposal else {"kind": draft["kind"], "data": payload}
        headers = {"Idempotency-Key": identifier}
        if proposal:
            headers["If-Match"] = f'"{proposal["revision"]}"'

        def accepted(value, *_):
            if draft["kind"] == "voice" and draft["local"]:
                references = self.cache.get("voice_references", private=True) or {}
                references[value["id"]] = draft["local"]
                self.cache.put("voice_references", references, private=True)
            self.remove_draft(identifier)
            callback(value)

        self.request("POST", endpoint, accepted, data=data, token=self.token, headers=headers)

    def voice_access(self, company, contacts, model, callback, *, fetch=False, failed=None):
        self.request("POST", "voices/fetch" if fetch else "voices/access", callback, token=self.token,
                     data={"company_id": company, "contact_ids": contacts, "model_version": model}, failed=failed)
