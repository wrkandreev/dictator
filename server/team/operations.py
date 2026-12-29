import json
import unicodedata
from collections import defaultdict
from datetime import timedelta
from uuid import uuid4

from dictator_desktop.glossary import GlossaryFormatError, parse_glossary, phrase_words
from dictator_desktop.speakers import EMBEDDING_VERSION
from django.conf import settings
from django.db import transaction
from django.db.models import F, Max, Q
from django.utils import timezone
from rest_framework.exceptions import APIException, ValidationError

from .models import (
    Audit,
    Authorization,
    Company,
    Contact,
    DirectoryChange,
    Glossary,
    GlossaryRevision,
    ImportDraft,
    TeamState,
    User,
    VoiceSample,
)

EMPTY = {"version": 1, "name": "Тензум", "terms": []}
DEFAULT_GLOSSARY_ID = "tenzum"
IT_GLOSSARY_ID = "it"
MAX_IMPORT_BYTES = 2 * 1024 * 1024


class StaleRevision(APIException):
    status_code = 412
    default_detail = "Данные изменились. Откройте актуальную версию."
    default_code = "stale_revision"


class DuplicateKey(APIException):
    status_code = 409
    default_detail = "Этот ключ уже использован для другой версии предложения."
    default_code = "duplicate_key"


def locked_state():
    return TeamState.objects.select_for_update().get(pk=1)


def glossary_at(revision):
    return GlossaryRevision.objects.get(revision=revision).snapshot if revision else EMPTY


def default_glossary():
    return Glossary.objects.get(pk=DEFAULT_GLOSSARY_ID)


def audit(actor, action, entity):
    Audit.objects.create(actor=actor, action=action, entity=str(entity))


def clean_glossary(raw, allow_empty=False):
    if len(raw) > MAX_IMPORT_BYTES:
        raise ValidationError({"file": "Размер словаря превышает 2 МБ."})
    try:
        # The existing desktop accepts only populated files. The server also supports
        # publishing an explicitly empty snapshot.
        data = json.loads(raw.decode("utf-8-sig"))
        if (allow_empty and isinstance(data, dict) and data.get("terms") == []
                and type(data.get("version")) is int and data["version"] == 1
                and isinstance(data.get("name"), str) and data["name"].strip()):
            name, terms = data["name"].strip(), []
        else:
            name, terms = parse_glossary(raw)
    except (GlossaryFormatError, UnicodeError, ValueError, RecursionError) as error:
        raise ValidationError({"file": str(error)}) from error
    if len(name) > 160 or any(unicodedata.category(char).startswith("C") for char in name):
        raise ValidationError({"name": "Название должно занимать одну строку и содержать до 160 символов."})
    if len(terms) > 10_000:
        raise ValidationError({"terms": "В одном словаре допустимо до 10 000 терминов."})
    entries = []
    canonical = set()
    for i, term in enumerate(terms, start=1):
        for field in ("term", "variants"):
            for value in [term["term"]] if field == "term" else term.get("variants", []):
                if len(value) > 160 or not phrase_words(value) or any(c in value for c in "\r\n\t"):
                    raise ValidationError({f"terms.{i}.{field}": "Ожидается поддерживаемое написание в одну строку."})
        if len(term.get("description", "")) > 1000 or len(term.get("sources", [])) > 20 or any(
            len(src) > 500 for src in term.get("sources", [])
        ):
            raise ValidationError({f"terms.{i}": "Сократите пояснение или источники."})
        if len(term.get("variants", [])) > 50:
            raise ValidationError({f"terms.{i}.variants": "Допустимо до 50 вариантов."})
        key = phrase_words(term["term"])
        if key in canonical:
            raise ValidationError({f"terms.{i}.term": "Такое основное написание уже есть в этом файле."})
        canonical.add(key)
        variants = {phrase_words(s): s.strip() for s in reversed(term.get("variants", [])) if phrase_words(s) != key}
        entries.append({
            **{k: term[k] for k in ("description", "sources", "ambiguous", "exact_only") if k in term},
            "term": term["term"].strip(), "variants": list(variants.values()),
        })
    return {**EMPTY, "name": name, "terms": entries}


def glossary_diff(old, new):
    before, after = ({phrase_words(row["term"]): row for row in item["terms"]} for item in (old, new))
    aliases = defaultdict(list)
    for row in new["terms"]:
        for spelling in {phrase_words(s) for s in (row["term"], *row["variants"])}:
            aliases[spelling].append(row)
    return {
        "added": [v["term"] for k, v in after.items() if k not in before],
        "changed": [v["term"] for k, v in after.items() if k in before and v != before[k]],
        "removed": [v["term"] for k, v in before.items() if k not in after],
        "unchanged": [v["term"] for k, v in after.items() if k in before and v == before[k]],
        "conflicts": [
            {"phrase": " ".join(key), "terms": [row["term"] for row in rows]}
            for key, rows in aliases.items() if len(rows) > 1 and not all(row.get("ambiguous") for row in rows)
        ],
    }


def resolve_aliases(snapshot, conflicts, choices):
    rows = [dict(row, variants=list(row["variants"])) for row in snapshot["terms"]]
    for conflict, owner in zip(conflicts, choices, strict=True):
        phrase = conflict["phrase"]
        key = phrase_words(phrase)
        if owner not in {*conflict["terms"], "keep-spoken"}:
            raise ValidationError({"terms": "Выберите решение для каждого конфликта."})
        for row in rows:
            if row["term"] != owner:
                row["variants"] = [alias for alias in row["variants"] if phrase_words(alias) != key]
        if owner == "keep-spoken":
            existing = next((row for row in rows if phrase_words(row["term"]) == key), None)
            if existing:
                if existing["variants"]:
                    raise ValidationError({"terms": f"У термина «{existing['term']}» есть другие формы. Сначала уточните его в JSON."})
                existing.update(ambiguous=True, exact_only=True)
            else:
                rows.append({"term": phrase, "variants": [], "ambiguous": True, "exact_only": True})
    return {**snapshot, "terms": rows}


def merge_glossary(old, incoming):
    rows = {phrase_words(row["term"]): row for row in old["terms"]}
    for row in incoming["terms"]:
        key = phrase_words(row["term"])
        prior = rows.get(key, {})
        variants = {phrase_words(s): s for s in [*prior.get("variants", []), *row.get("variants", [])]}
        rows[key] = {**prior, **row, "variants": list(variants.values())}
    return {**old, "terms": list(rows.values())}


def glossary_by_name(name):
    return next((item for item in Glossary.objects.all() if item.name.casefold() == name.casefold()), None)


def publish_glossary(state, actor, snapshot, expected, *, glossary):
    if (glossary.revision if glossary else 0) != expected:
        raise StaleRevision()
    snapshot = clean_glossary(json.dumps(snapshot, ensure_ascii=False).encode(), allow_empty=True)
    old = glossary_at(expected)
    if glossary_diff(old, snapshot)["conflicts"]:
        raise ValidationError({"terms": "Разрешите конфликт вариантов перед публикацией."})
    if glossary is None:
        if glossary_by_name(snapshot["name"]):
            raise StaleRevision("Словарь с таким названием уже появился. Загрузите файл повторно.")
        glossary = Glossary.objects.create(id=uuid4().hex, name=snapshot["name"])
    snapshot["name"] = glossary.name
    if expected and snapshot == old:
        return expected
    state.glossary_revision += 1
    GlossaryRevision.objects.create(revision=state.glossary_revision, snapshot=snapshot, actor=actor, glossary=glossary)
    glossary.revision = state.glossary_revision
    glossary.term_count = len(snapshot["terms"])
    glossary.save(update_fields=["revision", "term_count"])
    state.save(update_fields=["glossary_revision"])
    audit(actor, "glossary_published", state.glossary_revision)
    return state.glossary_revision


@transaction.atomic
def preview_import(actor, raw, mode, glossary=None):
    locked_state()
    ImportDraft.objects.filter(created__lt=timezone.now() - timedelta(hours=24)).delete()
    incoming = clean_glossary(raw, allow_empty=mode == "replace")
    glossary = Glossary.objects.get(pk=glossary.pk) if glossary else glossary_by_name(incoming["name"])
    revision = glossary.revision if glossary else 0
    old = glossary_at(revision)
    old = {**old, "name": glossary.name if glossary else incoming["name"]}
    snapshot = merge_glossary(old, incoming) if mode == "merge" else {**incoming, "name": old["name"]}
    changes = glossary_diff(old, snapshot)
    meta = json.loads(raw.decode("utf-8-sig"))
    changes["source_notes"] = {key: meta[key] for key in ("review", "coverage") if key in meta}
    return ImportDraft.objects.create(actor=actor, base_revision=revision, glossary=glossary,
                                      snapshot=snapshot, changes=changes, mode=mode)


def visible_companies(user):
    active = Company.objects.filter(active=True)
    return active if user.is_staff else active.filter(members=user)


def directory_event(state, company, kind, item_id, deleted=False):
    state.directory_revision += 1
    DirectoryChange.objects.create(revision=state.directory_revision, company=company,
                                   kind=kind, item_id=item_id, deleted=deleted)
    state.save(update_fields=["directory_revision"])


def change_access(company, users=()):
    affected = Q(is_staff=True) | Q(pk__in=company.members.values("id")) | Q(pk__in=list(users))
    User.objects.filter(affected).update(access_revision=F("access_revision") + 1)


def voice_api_mode():
    # Desktop v1 uses "approved" for direct uploads and reads eligibility per contact.
    return "approved" if settings.TEAM_VOICES_MODE == "development" else settings.TEAM_VOICES_MODE


def current_authorizations():
    return Authorization.objects.filter(active=True, until__gt=timezone.now())


def proposal_authorization(contact, values):
    if settings.TEAM_VOICES_MODE == "development":
        return None
    evidence = current_authorizations().filter(contact=contact, pk=values.get("authorization_id")).first()
    if evidence is None:
        raise ValidationError({"authorization_id": "Подтверждение отсутствует или истекло."})
    return evidence


def usable_samples():
    samples = VoiceSample.objects.filter(
        active=True, vector__isnull=False, contact__active=True, contact__company__active=True,
        model_version=EMBEDDING_VERSION,
    )
    if settings.TEAM_VOICES_MODE == "test":
        return samples.filter(synthetic=True)
    if voice_api_mode() == "approved":
        allowed = Q(authorization__active=True, authorization__until__gt=timezone.now(),
                    authorization__contact_id=F("contact_id"))
        if settings.TEAM_VOICES_MODE == "development":
            allowed |= Q(authorization__isnull=True)
        return samples.filter(allowed, synthetic=False)
    return samples.none()


def company_data(company):
    return {"id": str(company.pk), "name": company.name}


def contact_data(contact):
    return {"id": str(contact.pk), "company_id": str(contact.company_id), "name": contact.name, "role": contact.role}


def profile_data(sample):
    return {"id": str(sample.pk), "contact_id": str(sample.contact_id), "model_version": sample.model_version}


def directory_view(user, previous, access):
    companies = visible_companies(user)
    changes = DirectoryChange.objects.filter(company__in=companies)
    revision = changes.aggregate(value=Max("revision"))["value"] or 0
    full = previous is None or access != user.access_revision or previous > revision
    since = 0 if full else previous
    profiles = usable_samples().filter(contact__company__in=companies)
    contacts = Contact.objects.filter(company__in=companies, active=True)
    rows = changes.filter(revision__gt=since, revision__lte=revision)
    deleted = {}
    groups = {}
    for kind, current in (("companies", companies), ("contacts", contacts), ("profiles", profiles)):
        target = current if full else current.filter(pk__in=rows.filter(kind=kind).values("item_id"))
        serializer = {"companies": company_data, "contacts": contact_data, "profiles": profile_data}[kind]
        groups[kind] = [serializer(item) for item in target]
        changed_ids = set(rows.filter(kind=kind).values_list("item_id", flat=True))
        deleted[kind] = [] if full else sorted({str(i) for i in changed_ids} - {row["id"] for row in groups[kind]})
    return {"from_revision": since, "to_revision": revision, "full": full, "upserts": groups,
            "deleted_ids": deleted, "access_revision": user.access_revision}


def revoke_samples(state, samples, actor):
    for sample in samples.select_related("contact__company"):
        if not sample.active:
            continue
        sample.active = False
        sample.vector = None
        sample.save(update_fields=["active", "vector"])
        company = sample.contact.company
        directory_event(state, company, "profiles", sample.pk, deleted=True)
        change_access(company)
        audit(actor, "voice_revoked", sample.pk)
