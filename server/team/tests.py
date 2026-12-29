import json
from datetime import timedelta
from uuid import uuid4

from dictator_desktop.speakers import EMBEDDING_VERSION
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from .models import (
    Authorization,
    Company,
    Contact,
    Glossary,
    GlossaryRevision,
    Proposal,
    TeamState,
    User,
    VoiceSample,
)

TEST_PASSWORD = "Dictator-Test-Example!2716"
TEST_NEW_PASSWORD = "Dictator-Test-Changed!7832"
API = "/api/v1/"


class TeamTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser("operator", password=TEST_PASSWORD)
        cls.alex = User.objects.create_user("test_a", password=TEST_PASSWORD, must_change_password=True)
        cls.boris = User.objects.create_user("test_b", password=TEST_PASSWORD)

    def setUp(self):
        self.api = APIClient()
        self.client.force_login(self.admin)

    def login(self, username="test_b", password=TEST_PASSWORD):
        return self.api.post(API + "sessions", {"username": username, "password": password, "device": "Тест"},
                             format="json")

    def connect(self, username="test_b"):
        reply = self.login(username)
        self.assertEqual(reply.status_code, 201, reply.json())
        self.api.credentials(HTTP_AUTHORIZATION="Token " + reply.json()["token"])
        return reply.json()["token"]

    def import_glossary(self, spelling, *, mode="merge", aliases=None):
        value = {"version": 1, "name": "Тензум", "terms": [
            {"term": spelling, "variants": aliases or ["тен зум"], "exact_only": True},
        ]}
        return self.client.post("/admin/team/glossaryrevision/import/", {
            "file": SimpleUploadedFile("test.json", json.dumps(value, ensure_ascii=False).encode()), "mode": mode,
        })

    def publish(self, location):
        return self.client.post(location, {"confirmed": "1"})

    def proposal(self, kind, data, key=None):
        return self.api.post(API + "proposals", {"kind": kind, "data": data},
                             format="json", HTTP_IDEMPOTENCY_KEY=str(key or uuid4()))

    def review(self, proposal, data=None, **extra):
        return self.client.post(f'/admin/team/proposal/review/{proposal["id"]}/', {
            "revision": proposal["revision"], "action": "publish", "data": json.dumps(data or proposal["data"]),
            **extra,
        })

    @override_settings(TRUST_PROXY=True)
    def test_login_throttle_uses_the_peer_reported_by_the_local_proxy(self):
        from .security import verified_peer

        client = RequestFactory()
        request = client.get("/", REMOTE_ADDR="127.0.0.1", HTTP_X_DICTATOR_CLIENT_IP="192.0.2.10")
        self.assertEqual(verified_peer(request), "192.0.2.10")
        request = client.get("/", REMOTE_ADDR="192.0.2.20", HTTP_X_DICTATOR_CLIENT_IP="192.0.2.10")
        self.assertEqual(verified_peer(request), "192.0.2.20")
        request = client.get("/", REMOTE_ADDR="127.0.0.1", HTTP_X_DICTATOR_CLIENT_IP="192.0.2.10, 192.0.2.20")
        self.assertEqual(verified_peer(request), "127.0.0.1")

    def test_password_change_device_logout_and_block(self):
        self.assertTrue(self.login("test_a").json()["password_change"])
        update = self.api.post(API + "password/change", {
            "username": "test_a", "password": TEST_PASSWORD, "new_password": TEST_NEW_PASSWORD,
        }, format="json")
        self.assertEqual(update.status_code, 204, update.content)
        first = self.login("test_a", TEST_NEW_PASSWORD).json()["token"]
        second = self.login("test_a", TEST_NEW_PASSWORD).json()["token"]
        self.api.credentials(HTTP_AUTHORIZATION=f"Token {first}")
        self.assertEqual(self.api.delete(API + "sessions/current").status_code, 204)
        self.assertEqual(self.api.get(API + "state").status_code, 401)
        self.api.credentials(HTTP_AUTHORIZATION=f"Token {second}")
        self.assertEqual(self.api.get(API + "state").status_code, 200)
        account = User.objects.get(pk=self.alex.pk)
        account.is_active = False
        account.save(update_fields=["is_active"])
        self.assertEqual(self.api.get(API + "state").status_code, 401)

    def test_import_moderation_etag_and_stale_preview(self):
        self.connect()
        first = self.import_glossary("Тензум")
        stale = self.import_glossary("Тензум Сервис", aliases=["сервис тен зум"])
        self.assertEqual(first.status_code, 302)
        self.assertEqual(self.publish(first.url).status_code, 302)
        self.assertEqual(self.publish(stale.url).status_code, 200)
        data = self.api.get(API + "glossary")
        self.assertEqual(data.json()["snapshot"]["terms"][0]["term"], "Тензум")
        self.assertEqual(self.api.get(API + "glossary", HTTP_IF_NONE_MATCH=data.headers["ETag"]).status_code, 304)
        self.publish(self.import_glossary("Тензум").url)
        self.assertEqual(GlossaryRevision.objects.count(), 1)
        self.assertEqual(self.import_glossary("Тензум", aliases=[""]).status_code, 200)
        colliding = self.import_glossary("Тензум Сервис")
        self.assertEqual(self.publish(colliding.url).status_code, 200)
        self.assertEqual(GlossaryRevision.objects.count(), 1)

    def test_dictionary_catalog_keeps_versions_and_imports_separate(self):
        self.connect()
        call_command("seed_it_glossary", verbosity=0)
        call_command("seed_it_glossary", verbosity=0)
        self.assertEqual(self.api.get(API + "glossary").json()["revision"], 0)
        self.assertEqual(GlossaryRevision.objects.count(), 1)

        def upload(name, term):
            payload = {"version": 1, "name": name, "terms": [{"term": term, "variants": ["пример фразы"]}]}
            return self.client.post("/admin/team/glossaryrevision/import/", {
                "file": SimpleUploadedFile("glossary.json", json.dumps(payload).encode()), "mode": "merge",
            })

        tenzum = upload("Тензум", "Тензум")
        products = upload("Продукты", "Продукт А")
        self.assertEqual(self.publish(tenzum.url).status_code, 302)
        self.assertEqual(self.publish(products.url).status_code, 302)
        catalog = self.api.get(API + "glossaries").json()
        items = {entry["name"]: entry for entry in catalog["glossaries"]}
        self.assertEqual(set(items), {"IT-термины", "Тензум", "Продукты"})
        self.assertEqual(catalog["revision"], 3)
        product = items["Продукты"]
        path = API + f'glossaries/{product["id"]}/{product["revision"]}'
        self.assertEqual(self.api.get(path).json()["snapshot"]["terms"][0]["term"], "Продукт А")
        self.assertEqual(self.api.get(API + f'glossaries/it/{product["revision"]}').status_code, 404)
        self.assertEqual(self.api.get(API + "glossary").json()["revision"], items["Тензум"]["revision"])
        self.assertEqual(Glossary.objects.get(pk="it").revision, 1)

    def test_proposal_idempotency_edit_and_publish(self):
        self.connect()
        key = uuid4()
        term = {"term": "Тензум", "variants": ["тен зум"]}
        first = self.proposal("term", term, key)
        self.assertEqual(first.status_code, 201, first.json())
        row = first.json()
        self.assertEqual(self.proposal("term", term, key).json()["id"], row["id"])
        self.assertEqual(self.proposal("term", {**term, "term": "Другая запись"}, key).status_code, 409)
        self.assertEqual(self.api.get(API + f"proposals?key={key}").json()[0]["id"], row["id"])
        self.assertEqual(self.review(row, action="changes", comment="Укажите источник.").status_code, 302)
        amended = self.api.post(API + f'proposals/{row["id"]}/resubmit', {**term, "sources": ["https://example.test/"]},
                                format="json", HTTP_IF_MATCH='"2"', HTTP_IDEMPOTENCY_KEY=str(uuid4()))
        self.assertEqual(amended.status_code, 200, amended.json())
        self.assertEqual(self.review(amended.json()).status_code, 302)
        self.assertEqual(Proposal.objects.get(pk=row["id"]).status, Proposal.Status.PUBLISHED)
        self.assertEqual(TeamState.objects.get(pk=1).glossary_revision, 1)

    def test_directory_isolation_membership_and_contact_proposals(self):
        self.connect()
        first = self.proposal("directory", {"company_name": "Компания А", "name": "Мария", "role": "Редактор"}).json()
        self.assertEqual(self.review(first).status_code, 302)
        home = self.api.get(API + "directory").json()
        self.assertEqual(home["upserts"]["contacts"][0]["name"], "Мария")
        company = Company.objects.get(name="Компания А")
        self.client.force_login(self.admin)
        self.api.credentials()
        self.assertEqual(self.login("test_a").status_code, 200)
        User.objects.filter(pk=self.alex.pk).update(must_change_password=False)
        self.connect("test_a")
        self.assertEqual(self.api.get(API + "directory").json()["upserts"]["contacts"], [])
        self.assertEqual(self.proposal("directory", {"company_id": str(company.pk), "name": "Мария"}).status_code, 404)
        self.assertEqual(self.api.get(API + f'proposals/{first["id"]}').status_code, 404)
        self.assertEqual(self.api.get(API + "state").json()["directory"]["changed_contacts"], 0)

    def test_create_company_and_contact_with_immediate_directory_update(self):
        self.connect()
        company_url = API + f"directory/companies/{uuid4()}"
        contact_url = API + f"directory/contacts/{uuid4()}"
        first = self.api.put(company_url, {"company_name": "Маяк"}, format="json")
        self.assertEqual(first.status_code, 201, first.json())
        company_id = first.json()["id"]
        self.assertEqual(self.api.put(company_url, {"company_name": "Маяк"}, format="json").status_code, 200)
        self.assertEqual(self.api.put(company_url, {"company_name": "Другая"}, format="json").status_code, 409)
        values = {"name": "Анна", "company_id": company_id, "role": "Инженер"}
        saved = self.api.put(contact_url, values, format="json")
        self.assertEqual(saved.status_code, 201, saved.json())
        self.assertEqual(self.api.put(contact_url, values, format="json").json(), saved.json())
        hidden = Company.objects.create(name="Закрытая компания")
        denied = self.api.put(API + f"directory/contacts/{uuid4()}", dict(values, company_id=str(hidden.pk)), format="json")
        self.assertEqual(denied.status_code, 404)
        combo_url = API + f"directory/contacts/{uuid4()}"
        combo = {"company_name": "Парус", "name": "Борис"}
        self.assertEqual(self.api.put(combo_url, combo, format="json").status_code, 201)
        self.assertEqual(self.api.put(combo_url, combo, format="json").status_code, 200)
        directory = self.api.get(API + "directory").json()["upserts"]
        self.assertEqual({row["name"] for row in directory["companies"]}, {"Маяк", "Парус"})
        self.assertEqual({row["name"] for row in directory["contacts"]}, {"Анна", "Борис"})
        self.assertFalse(Proposal.objects.exists())

    @override_settings(TEAM_VOICES_MODE="approved")
    def test_voice_publication_limits_and_revocation(self):
        self.connect()
        first = self.proposal("directory", {"company_name": "Маяк", "name": "Мария"}).json()
        self.assertEqual(self.review(first).status_code, 302)
        contact = Contact.objects.get(name="Мария")
        evidence = Authorization.objects.create(contact=contact, reference="Тестовое подтверждение",
                                                until=timezone.now() + timedelta(days=1))
        payload = {"contact_id": str(contact.pk), "authorization_id": evidence.pk, "identified_by": "Test fixture",
                   "duration_ms": 10_000, "vector": [1.0, *([0.0] * 191)], "model_version": EMBEDDING_VERSION}
        self.assertEqual(self.proposal("voice", dict(payload, vector=[1.0])).status_code, 400)
        with override_settings(TEAM_VOICES_MODE="test"):
            self.assertEqual(self.proposal("voice", payload).status_code, 403)
        reply = self.proposal("voice", payload)
        self.assertEqual(reply.status_code, 201, reply.json())
        row = reply.json()
        self.assertNotIn("vector", row["data"])
        self.assertEqual(self.review(row).status_code, 302)
        sample = VoiceSample.objects.get(contact=contact)
        self.assertNotIn("vector", Proposal.objects.get(pk=row["id"]).payload)
        request = {"company_id": str(contact.company_id), "contact_ids": [str(contact.pk)],
                   "model_version": EMBEDDING_VERSION}
        found = self.api.post(API + "voices/fetch", request, format="json")
        self.assertEqual(found.json()["samples"][0]["vector"], payload["vector"])
        revision = found.json()["access_revision"]
        from .operations import locked_state, revoke_samples
        revoke_samples(locked_state(), VoiceSample.objects.filter(pk=sample.pk), self.admin)
        reply = self.api.post(API + "voices/access", request, format="json")
        self.assertEqual(reply.json()["samples"], [])
        self.assertGreater(reply.json()["access_revision"], revision)
        self.assertIsNone(VoiceSample.objects.get(pk=sample.pk).vector)

    @override_settings(TEAM_VOICES_MODE="development")
    def test_development_voice_sync_respects_directory_access_and_revocation(self):
        self.connect()
        company = Company.objects.create(name="Маяк")
        company.members.add(self.boris)
        contact = Contact.objects.create(company=company, name="Анна")
        hidden = Contact.objects.create(company=Company.objects.create(name="Парус"), name="Анна")
        self.assertEqual(self.api.get(API + "state").json()["voices_mode"], "approved")
        catalog = self.api.get(API + "voices/publishing").json()
        self.assertTrue(catalog["enabled"])
        self.assertEqual([(row["id"], row["eligible"]) for row in catalog["contacts"]], [(str(contact.pk), True)])
        payload = {"contact_id": str(contact.pk), "duration_ms": 10_000, "model_version": EMBEDDING_VERSION,
                   "vector": [1.0, *([0.0] * 191)]}
        endpoint = API + f"voices/samples/{uuid4()}"
        self.assertEqual(self.api.put(endpoint, dict(payload, contact_id=str(hidden.pk)), format="json").status_code, 404)
        self.assertEqual(self.api.put(endpoint, payload, format="json").status_code, 201)
        self.assertEqual(self.api.put(endpoint, payload, format="json").status_code, 200)
        sample = VoiceSample.objects.get()
        self.assertIsNone(sample.authorization_id)
        request = {"company_id": str(company.pk), "contact_ids": [str(contact.pk)], "model_version": EMBEDDING_VERSION}
        self.assertEqual(self.api.post(API + "voices/fetch", request, format="json").json()["samples"][0]["id"],
                         str(sample.pk))
        with override_settings(TEAM_VOICES_MODE="approved"):
            self.assertEqual(self.api.get(API + "directory").json()["upserts"]["profiles"], [])
        from .operations import locked_state, revoke_samples
        revoke_samples(locked_state(), VoiceSample.objects.filter(pk=sample.pk), self.admin)
        self.assertEqual(self.api.put(endpoint, payload, format="json").json()["code"], "voice_inactive")
        self.assertEqual(self.api.post(API + "voices/fetch", request, format="json").json()["samples"], [])

    @override_settings(TEAM_VOICES_MODE="development")
    def test_colleague_can_fetch_both_samples_for_one_contact(self):
        self.connect()
        company = Company.objects.create(name="Маяк")
        company.members.add(self.boris)
        contact = Contact.objects.create(company=company, name="Анна")
        query = {"company_id": str(company.pk), "contact_ids": [str(contact.pk)], "model_version": EMBEDDING_VERSION}
        expected = {}
        for first, second in [(1., 0.), (.6, .8)]:
            sample = str(uuid4())
            expected[sample] = [first, second, *([0.] * 190)]
            response = self.api.put(API + f"voices/samples/{sample}", {
                "contact_id": str(contact.pk), "duration_ms": 10000, "model_version": EMBEDDING_VERSION,
                "vector": expected[sample],
            }, format="json")
            self.assertEqual(response.status_code, 201, response.json())
        self.alex.must_change_password = False
        self.alex.save(update_fields=["must_change_password"])
        self.api = APIClient()
        self.connect("test_a")
        self.assertEqual(self.api.post(API + "voices/fetch", query, format="json").status_code, 404)
        company.members.add(self.alex)
        allowed = self.api.post(API + "voices/access", query, format="json").json()["samples"]
        self.assertEqual({row["id"] for row in allowed}, set(expected))
        samples = self.api.post(API + "voices/fetch", query, format="json").json()["samples"]
        self.assertEqual({row["id"]: row["vector"] for row in samples}, expected)
        self.assertEqual({row["contact_id"] for row in samples}, {str(contact.pk)})

    @override_settings(TEAM_VOICES_MODE="approved")
    def test_voice_publishes_directly_once_for_an_authorized_contact(self):
        self.connect()
        company = Company.objects.create(name="Маяк")
        company.members.add(self.boris)
        contact = Contact.objects.create(company=company, name="Мария")
        other = Contact.objects.create(company=Company.objects.create(name="Другая"), name="Иван")
        endpoint = API + f"voices/samples/{uuid4()}"
        payload = {"contact_id": str(contact.pk), "duration_ms": 10_000,
                   "vector": [1.0, *([0.0] * 191)], "model_version": EMBEDDING_VERSION}
        catalog = self.api.get(API + "voices/publishing").json()["contacts"]
        self.assertEqual([(row["id"], row["eligible"]) for row in catalog], [(str(contact.pk), False)])
        self.assertEqual(self.api.put(endpoint, payload, format="json").status_code, 403)
        self.assertEqual(self.api.put(endpoint, dict(payload, contact_id=str(other.pk)), format="json").status_code, 404)
        self.assertFalse(VoiceSample.objects.exists())
        evidence = Authorization.objects.create(contact=contact, reference="Тест", until=timezone.now() + timedelta(days=1))
        self.assertTrue(self.api.get(API + "voices/publishing").json()["contacts"][0]["eligible"])
        with override_settings(TEAM_VOICES_MODE="drafts_only"):
            self.assertEqual(self.api.put(endpoint, payload, format="json").status_code, 403)
        reply = self.api.put(endpoint, payload, format="json")
        self.assertEqual(reply.status_code, 201, reply.json())
        self.assertEqual(self.api.put(endpoint, payload, format="json").status_code, 200)
        self.assertEqual(self.api.put(endpoint, dict(payload, duration_ms=13_000), format="json").status_code, 409)
        self.assertFalse(Proposal.objects.exists())
        sample = VoiceSample.objects.get()
        self.assertEqual(sample.author, self.boris)
        self.assertEqual(sample.authorization, evidence)
        self.assertEqual(self.api.get(API + "directory").json()["upserts"]["profiles"][0]["id"], str(sample.pk))
        from .operations import locked_state, revoke_samples
        revoke_samples(locked_state(), VoiceSample.objects.filter(pk=sample.pk), self.admin)
        self.assertEqual(self.api.put(endpoint, payload, format="json").json()["code"], "voice_inactive")
        self.assertFalse(VoiceSample.objects.get().active)
