import base64
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import requests
from django.contrib.auth.models import Group
from django.db import connections
from django.test import (
    Client,
    TestCase,
    TransactionTestCase,
    override_settings,
    skipUnlessDBFeature,
)
from django.utils import timezone
from rest_framework.test import APIClient

from .models import YANDEX_GROUP, Device, User, YandexLogin

START = "/api/v1/sessions/yandex"
POLL = START + "/poll"
CALLBACK = "/auth/yandex/callback/"
CONFIRM = "/auth/yandex/confirm/"
PASSWORD = "Example-only-local-pass-342"


@override_settings(YANDEX_CLIENT_ID="demo", YANDEX_CLIENT_SECRET="fake")
class YandexTests(TestCase):
    def setUp(self):
        self.api = APIClient()
        self.user = User.objects.create_user("existing", email="employee@example.org", yandex_id="4624")
        self.group = Group.objects.get(name=YANDEX_GROUP)
        self.user.groups.add(self.group)
        self.info = {"id": "4624", "client_id": "demo", "default_email": self.user.email}
        self.network = self.enterContext(patch("requests.sessions.Session.send", side_effect=self.provider))

    def provider(self, prepared, **kwargs):
        response = requests.Response()
        response.status_code = 200
        if prepared.url == "https://oauth.yandex.ru/token":
            self.assertEqual(prepared.method, "POST")
            self.assertTrue(prepared.headers["Authorization"].startswith("Basic "))
            data = parse_qs(prepared.body)
            self.assertEqual(data["code"], ["demo-code"])
            digest = hashlib.sha256(data["code_verifier"][0].encode()).digest()
            self.assertEqual(base64.urlsafe_b64encode(digest).decode().rstrip("="), self.challenge)
            value = {"access_token": "demo-access", "token_type": "bearer"}
        else:
            self.assertEqual(prepared.url, "https://login.yandex.ru/info?format=json")
            self.assertEqual(prepared.headers["Authorization"], "OAuth demo-access")
            value = self.info
        response._content = json.dumps(value).encode()
        return response

    def start(self):
        response = self.api.post(START, {"device": "Example laptop"}, format="json")
        self.assertEqual(response.status_code, 201)
        self.assertIn("no-store", response["Cache-Control"])
        self.login = response.json()
        self.begin = f'/auth/yandex/{self.login["browser"]}/'
        location = self.client.get(self.begin, secure=True)["Location"]
        self.assertNotIn(self.login["secret"], location)
        self.assertNotIn("client_secret", location)
        auth = urlparse(location)
        self.assertEqual(auth.netloc, "oauth.yandex.ru")
        query = parse_qs(auth.query)
        self.assertEqual(query["scope"], ["login:email"])
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertEqual(query["redirect_uri"], ["https://testserver" + CALLBACK])
        self.challenge = query["code_challenge"][0]
        self.params = {"state": query["state"][0], "code": "demo-code"}

    def callback(self):
        response = self.client.get(CALLBACK, self.params, secure=True)
        if response.status_code == 302:
            # Django's test client follows relative redirects over HTTP by default.
            return self.client.get(response["Location"], secure=True)
        return response

    def confirm(self, **kwargs):
        return self.client.post(CONFIRM, {"browser": self.login["browser"], "action": "allow", **kwargs},
                                secure=True, HTTP_ORIGIN="https://testserver")

    def poll(self, **kwargs):
        return self.api.post(POLL, {"secret": self.login["secret"], **kwargs}, format="json")

    def approve(self):
        self.start()
        self.assertContains(self.callback(), self.login["code"])
        self.assertContains(self.confirm(), "Вход подтверждён")

    @override_settings(YANDEX_CLIENT_SECRET="")
    def test_disabled_by_default(self):
        self.assertEqual(self.api.post(START, {"device": "Laptop"}, format="json").status_code, 503)
        self.assertFalse(YandexLogin.objects.exists())

    def test_existing_account_and_single_use_session(self):
        self.start()
        self.assertEqual(self.poll().json(), {"pending": True})
        self.assertEqual(self.poll(secret="x" * 43).status_code, 410)
        self.assertContains(self.client.get(self.begin), "истёк")
        self.assertContains(self.client.get(CALLBACK, {"state": "other"}), "истёк")
        self.assertContains(Client().get(CALLBACK, self.params), "истёк")
        self.network.assert_not_called()
        page = self.callback()
        self.assertContains(page, self.login["code"])
        self.assertNotContains(page, "demo-access")
        self.assertContains(self.callback(), "истёк")
        self.assertEqual(self.poll().json(), {"pending": True})
        self.assertContains(self.confirm(), "Вход подтверждён")
        self.assertContains(self.confirm(), "истёк")
        token = self.poll().json()["token"]
        self.assertEqual(self.poll().status_code, 410)
        self.assertTrue(Device.objects.get().yandex)
        self.api.credentials(HTTP_AUTHORIZATION="Token " + token)
        self.assertEqual(self.api.get("/api/v1/state").json()["username"], "existing")
        self.assertEqual(self.api.get("/api/v1/glossaries").status_code, 200)
        self.assertEqual(self.api.get("/api/v1/directory").status_code, 200)
        self.assertEqual(User.objects.count(), 1)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.user.groups.remove(self.group)
        self.assertEqual(self.api.get("/api/v1/state").status_code, 401)

    def test_no_signup_or_auto_link_by_email(self):
        for invalid in [{"id": "987"}, {"client_id": "foreign"}, {"default_email": "other@example.org"},
                        {"default_email": ""}, {"id": None}]:
            with self.subTest(invalid=invalid), patch.dict(self.info, invalid):
                self.start()
                self.assertContains(self.callback(), "Вход в команду")
                self.assertEqual(self.poll().status_code, 410)
        self.user.yandex_id = None
        self.user.save()
        self.start()
        self.assertContains(self.callback(), "администратора")
        self.assertEqual(self.poll().status_code, 410)
        self.assertEqual(User.objects.count(), 1)

    def test_password_required_for_first_link_and_local_login_retained(self):
        self.user.set_password(PASSWORD)
        self.user.yandex_id = None
        self.user.is_staff = self.user.is_superuser = True
        self.user.save()
        local = self.api.post("/api/v1/sessions", {"username": self.user.username, "password": PASSWORD},
                              format="json").json()["token"]
        for password in ("wrong", PASSWORD):
            self.start()
            self.assertContains(self.callback(), "Текущий пароль Dictator")
            self.confirm(password=password)
            self.user.refresh_from_db()
            self.assertEqual(self.user.yandex_id, "4624" if password == PASSWORD else None)
            self.assertEqual(self.poll().status_code, 201 if password == PASSWORD else 410)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.user.yandex_id = None
        self.user.save(update_fields=["yandex_id"])
        self.assertEqual(Device.objects.count(), 1)
        self.api.credentials(HTTP_AUTHORIZATION="Token " + local)
        self.assertEqual(self.api.get("/api/v1/state").status_code, 200)

    def test_revocation_before_redemption(self):
        self.approve()
        self.group.user_set.remove(self.user)
        self.assertEqual(self.poll().status_code, 410)
        self.start()
        self.assertContains(self.callback(), "администратора")
        self.user.groups.add(self.group)
        self.approve()
        self.user.is_active = False
        self.user.save()
        self.assertEqual(self.poll().status_code, 410)
        self.assertFalse(Device.objects.exists())

    def test_cancel_expiry_and_duplicate_email(self):
        self.start()
        self.assertEqual(self.poll(cancel=True).status_code, 204)
        self.assertContains(self.callback(), "истёк")
        self.start()
        YandexLogin.objects.update(expires=timezone.now())
        self.assertEqual(self.poll().status_code, 410)
        self.start()
        self.callback()
        self.confirm(action="deny")
        self.assertEqual(self.poll().status_code, 410)
        User.objects.create_user("other", email=self.user.email.upper())
        self.start()
        self.assertContains(self.callback(), "администратора")
        self.assertEqual(self.poll().status_code, 410)
        self.assertFalse(Device.objects.exists())

    def test_approval_is_browser_and_csrf_bound(self):
        self.client = Client(enforce_csrf_checks=True)
        self.start()
        page = self.callback()
        self.assertEqual(page["Referrer-Policy"], "same-origin")
        self.assertEqual(page.wsgi_request.get_full_path(), "/auth/yandex/approve/")
        self.assertEqual(self.confirm().status_code, 403)
        data = {"action": "allow", "browser": self.login["browser"],
                "csrfmiddlewaretoken": self.client.cookies["csrftoken"].value}
        for origin in ("null", "https://other.example.org"):
            self.assertEqual(self.client.post(CONFIRM, data, secure=True, HTTP_ORIGIN=origin).status_code, 403)
        self.assertEqual(self.poll().json(), {"pending": True})
        self.assertContains(self.confirm(csrfmiddlewaretoken=data["csrfmiddlewaretoken"]), "подтверждён")

    def test_https_approval_with_referer_only(self):
        self.client = Client(enforce_csrf_checks=True)
        self.start()
        page = self.callback()
        data = {"action": "allow", "browser": self.login["browser"],
                "csrfmiddlewaretoken": self.client.cookies["csrftoken"].value}
        response = self.client.post(CONFIRM, data, secure=True, HTTP_REFERER=page.wsgi_request.build_absolute_uri())
        self.assertContains(response, "подтверждён")

    def test_two_browser_tabs_cannot_approve_each_others_request(self):
        self.start()
        previous = self.params
        self.start()
        self.assertContains(self.client.get(CALLBACK, previous), "истёк")
        self.network.assert_not_called()
        self.assertContains(self.callback(), self.login["code"])
        self.assertContains(self.confirm(browser="other-tab"), "истёк")
        self.assertEqual(self.poll().json(), {"pending": True})
        self.assertContains(self.confirm(), "Вход подтверждён")
        self.assertEqual(self.poll().status_code, 201)


@override_settings(YANDEX_CLIENT_ID="demo", YANDEX_CLIENT_SECRET="fake")
class ConcurrentRedemptionTests(TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_only_one_device_session_is_issued_for_concurrent_requests(self):
        user = User.objects.create_user("test", email="test@example.org", yandex_id="61494")
        user.groups.add(Group.objects.get_or_create(name=YANDEX_GROUP)[0])
        secret = "s" * 43
        YandexLogin.objects.create(
            user=user, started=True, auth_revision=user.auth_revision, device="test", code="123456",
            expires=timezone.now() + timedelta(minutes=1), secret_hash=hashlib.sha256(secret.encode()).hexdigest(),
        )
        barrier = Barrier(2)

        def redeem():
            try:
                barrier.wait(timeout=10)
                return APIClient().post(POLL, {"secret": secret}, format="json").status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = [pool.submit(redeem) for _ in range(2)]
        self.assertCountEqual([future.result() for future in responses], [201, 410])
        self.assertEqual(Device.objects.filter(yandex=True).count(), 1)
