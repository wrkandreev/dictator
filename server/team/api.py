import hashlib
import json
from uuid import UUID, uuid4

from django.conf import settings
from django.contrib.auth import authenticate, password_validation
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import connection, transaction
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import OpenApiParameter, extend_schema, inline_serializer
from knox.models import get_token_model
from rest_framework import serializers
from rest_framework.exceptions import (
    AuthenticationFailed,
    PermissionDenied,
    ValidationError,
)
from rest_framework.response import Response
from rest_framework.views import APIView, exception_handler

from . import schema
from .models import (
    Company,
    Contact,
    Device,
    Glossary,
    GlossaryRevision,
    Proposal,
    Submission,
    User,
    VoiceSample,
)
from .operations import (
    DuplicateKey,
    StaleRevision,
    audit,
    clean_glossary,
    company_data,
    contact_data,
    current_authorizations,
    default_glossary,
    directory_event,
    directory_view,
    glossary_at,
    glossary_diff,
    locked_state,
    profile_data,
    proposal_authorization,
    usable_samples,
    visible_companies,
    voice_api_mode,
)
from .security import reserve_attempt
from .serializers import (
    CompanyCreateSerializer,
    ContactCreateSerializer,
    DirectorySerializer,
    LoginSerializer,
    PasswordSerializer,
    SubmissionSerializer,
    VoiceRequestSerializer,
    VoiceSerializer,
    VoiceUploadSerializer,
    plain_json,
    proposal_data,
    validate_body,
)


def api_exception(error, context):
    response = exception_handler(error, context)
    if response is not None:
        code = response.data.get("detail", "") if isinstance(response.data, dict) else ""
        code = getattr(code, "code", getattr(error, "default_code",
                                            "not_found" if isinstance(error, Http404) else "error"))
        detail = response.data.get("detail") if isinstance(response.data, dict) else None
        response.data = {"code": code, "detail": detail or "Проверьте поля запроса.",
                         **({"fields": response.data} if detail is None else {})}
    return response


def nonnegative(query, key, default=None):
    value = query.get(key)
    if value is None:
        return default
    if not value.isascii() or not value.isdigit() or len(value) > 18:
        raise ValidationError({key: "Ожидается номер ревизии."})
    return int(value)


def conditional(request, value):
    body = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    etag = '"' + hashlib.sha256(body.encode()).hexdigest() + '"'
    current = request.headers.get("If-None-Match", "").split(",")
    response = Response(status=304) if etag in [item.strip() for item in current] else Response(value)
    response["ETag"] = etag
    return response


class TeamView(APIView):
    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response["Cache-Control"] = "private, no-store"
        return response

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if request.user.must_change_password:
            raise PermissionDenied("Сначала смените временный пароль.", code="password_change")


def issue_session(user, device, *, yandex=False):
    entry, value = get_token_model().objects.create(user)
    Device.objects.create(token=entry, name=device, yandex=yandex)
    audit(user, "yandex_session_created" if yandex else "session_created", entry.token_key)
    response = Response({"token": value, "expiry": entry.expiry}, status=201)
    response["Cache-Control"] = "no-store"
    return response


class SessionView(APIView):
    authentication_classes = []
    permission_classes = []

    @extend_schema(request=LoginSerializer, responses=inline_serializer("Session", fields={
        "token": serializers.CharField(required=False), "expiry": serializers.DateTimeField(required=False),
        "password_change": serializers.BooleanField(required=False),
    }))
    def post(self, request):
        data = validate_body(LoginSerializer, request.data)
        reserve_attempt(request, data["username"])
        with transaction.atomic():
            account = authenticate(request, username=data["username"], password=data["password"])
            if account is None:
                raise AuthenticationFailed("Проверьте логин и пароль.")
            user = User.objects.select_for_update().get(pk=account.pk)
            if not user.is_active or user.auth_revision != account.auth_revision:
                raise AuthenticationFailed("Учётные данные изменились. Войдите снова.")
            if user.must_change_password:
                return Response({"password_change": True})
            return issue_session(user, data["device"])

    def get_authenticate_header(self, request):
        return "Token"


class CurrentSession(TeamView):
    @extend_schema(responses={204: None})
    def delete(self, request):
        audit(request.user, "session_closed", request.auth.token_key)
        request.auth.delete()
        return Response(status=204)


class ChangePassword(SessionView):
    @extend_schema(request=PasswordSerializer, responses={204: None})
    def post(self, request):
        data = validate_body(PasswordSerializer, request.data)
        reserve_attempt(request, data["username"])
        with transaction.atomic():
            account = authenticate(request, username=data["username"], password=data["password"])
            if account is None:
                raise AuthenticationFailed("Проверьте логин и пароль.")
            user = User.objects.select_for_update().get(pk=account.pk)
            if not user.is_active or user.auth_revision != account.auth_revision:
                raise AuthenticationFailed("Учётные данные изменились.")
            try:
                password_validation.validate_password(data["new_password"], user)
            except DjangoValidationError as error:
                raise ValidationError({"new_password": error.messages}) from error
            if user.check_password(data["new_password"]):
                raise ValidationError({"new_password": "Выберите другой пароль."})
            user.set_password(data["new_password"])
            user.must_change_password = False
            user.save(update_fields=["password", "must_change_password"])
            audit(user, "password_changed", user.pk)
        return Response(status=204)


class StateView(TeamView):
    @extend_schema(responses={200: schema.State, 304: None},
                   parameters=[OpenApiParameter(key, int) for key in ("glossary", "directory", "access")])
    @transaction.atomic
    def get(self, request):
        state = locked_state()
        user = User.objects.get(pk=request.user.pk)
        previous = nonnegative(request.query_params, "glossary", 0)
        glossary = default_glossary()
        diff = {}
        if previous != glossary.revision and (previous == 0 or GlossaryRevision.objects.filter(
            glossary=glossary, revision=previous,
        ).exists()):
            diff = glossary_diff(glossary_at(previous), glossary_at(glossary.revision))
        directory = directory_view(user, nonnegative(request.query_params, "directory"),
                                   nonnegative(request.query_params, "access"))
        return conditional(request, {
            "team_id": str(state.instance_id), "team_name": "Тензум", "user_id": str(user.pk),
            "username": user.get_username(), "access_revision": user.access_revision,
            "glossary_catalog": state.glossary_revision,
            "glossary": {"revision": glossary.revision,
                         "changed_terms": sum(len(diff.get(k, [])) for k in ("added", "removed", "changed")),
                         "added": len(diff.get("added", [])), "changed": len(diff.get("changed", [])),
                         "removed": len(diff.get("removed", []))},
            "directory": {"revision": directory["to_revision"],
                          "changed_contacts": len(directory["upserts"]["contacts"]) + len(directory["deleted_ids"]["contacts"])},
            "voices_mode": voice_api_mode(),
        })


class GlossaryView(TeamView):
    @extend_schema(responses={200: schema.Glossary, 304: None})
    @transaction.atomic
    def get(self, request):
        locked_state()
        revision = default_glossary().revision
        return conditional(request, {"revision": revision, "snapshot": glossary_at(revision)})


class GlossaryCatalogView(TeamView):
    @extend_schema(responses={200: schema.GlossaryCatalog, 304: None})
    @transaction.atomic
    def get(self, request):
        state = locked_state()
        dictionaries = Glossary.objects.filter(revision__gt=0)
        return conditional(request, {"revision": state.glossary_revision, "glossaries": [
            {"id": item.id, "name": item.name, "revision": item.revision, "term_count": item.term_count}
            for item in dictionaries
        ]})


class GlossaryVersionView(TeamView):
    @extend_schema(operation_id="api_v1_glossary_version_retrieve", responses={200: schema.Glossary, 304: None})
    def get(self, request, glossary, revision):
        version = get_object_or_404(GlossaryRevision, glossary_id=glossary, revision=revision)
        return conditional(request, {"revision": version.revision, "snapshot": version.snapshot})


class DirectoryView(TeamView):
    @extend_schema(responses={200: schema.Directory, 304: None},
                   parameters=[OpenApiParameter("since", int), OpenApiParameter("access", int)])
    @transaction.atomic
    def get(self, request):
        locked_state()
        user = User.objects.get(pk=request.user.pk)
        return conditional(request, directory_view(user, nonnegative(request.query_params, "since"),
                                                   nonnegative(request.query_params, "access")))


def registered_company(state, user, name, pk=None):
    if pk and Company.objects.filter(pk=pk).exists():
        prior = visible_companies(user).filter(pk=pk, name=name).first()
        if prior is None:
            raise DuplicateKey()
        return prior, False
    matches = [company for company in visible_companies(user) if company.name.casefold() == name.casefold()]
    if len(matches) > 1:
        raise ValidationError("В справочнике несколько компаний с таким названием. Выберите нужную.")
    if matches:
        return matches[0], False
    company = Company.objects.create(pk=pk or uuid4(), name=name)
    company.members.add(user)
    directory_event(state, company, "companies", company.pk)
    audit(user, "company_created", company.pk)
    return company, True


class CompanyCreateView(TeamView):
    @extend_schema(request=CompanyCreateSerializer, responses={200: dict, 201: dict})
    @transaction.atomic
    def put(self, request, pk):
        state = locked_state()
        values = validate_body(CompanyCreateSerializer, request.data)
        company, created = registered_company(state, request.user, values["company_name"], pk)
        return Response(company_data(company), status=201 if created else 200)


class ContactCreateView(TeamView):
    @extend_schema(request=ContactCreateSerializer, responses={200: dict, 201: dict})
    @transaction.atomic
    def put(self, request, pk):
        state = locked_state()
        values = validate_body(ContactCreateSerializer, request.data)
        companies = visible_companies(request.user)
        prior = Contact.objects.filter(pk=pk).select_related("company").first()
        company_id = values.get("company_id")
        if company_id:
            company = get_object_or_404(companies, pk=company_id)
        elif prior:
            company = get_object_or_404(companies, pk=prior.company_id)
            if company.name.casefold() != values["company_name"].casefold():
                raise DuplicateKey()
        else:
            company, _ = registered_company(state, request.user, values["company_name"])
        fields = {"name": values["name"], "role": values["role"]}
        if prior:
            if not prior.active or prior.company_id != company.pk or any(
                getattr(prior, field) != value for field, value in fields.items()
            ):
                raise DuplicateKey()
            return Response({"company": company_data(company), "contact": contact_data(prior)})
        contact = Contact.objects.create(pk=pk, company=company, **fields)
        directory_event(state, company, "contacts", contact.pk)
        audit(request.user, "contact_created", contact.pk)
        return Response({"company": company_data(company), "contact": contact_data(contact)}, status=201)


def readable_proposals(user):
    return Proposal.objects.filter(
        Q(company__isnull=True) | Q(company__in=visible_companies(user)), author=user,
    )


def proposal_payload(kind, data, user):
    if kind == Proposal.Kind.TERM:
        allowed = {"term", "variants", "description", "sources", "ambiguous", "exact_only"}
        if set(data) - allowed:
            raise ValidationError({"data": "В заявке есть лишние поля."})
        snapshot = clean_glossary(json.dumps({"version": 1, "name": "Тензум", "terms": [data]}).encode())
        return snapshot["terms"][0], None
    if kind == Proposal.Kind.DIRECTORY:
        values = validate_body(DirectorySerializer, data)
        company = get_object_or_404(visible_companies(user), pk=values["company_id"]) if "company_id" in values else None
        return plain_json(values), company
    if voice_api_mode() != "approved":
        raise PermissionDenied("Голосовые заявки сейчас сохраняются только локально.")
    values = validate_body(VoiceSerializer, data)
    contact = get_object_or_404(Contact, pk=values["contact_id"], active=True, company__in=visible_companies(user))
    proposal_authorization(contact, values)
    return plain_json(values), contact.company


def submission_key(request):
    try:
        return UUID(request.headers.get("Idempotency-Key", ""))
    except ValueError as error:
        raise ValidationError({"Idempotency-Key": "Укажите идентификатор отправки UUID."}) from error


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def prior_submission(request, operation, key, checksum):
    prior = Submission.objects.filter(author=request.user, operation=operation, key=key).first()
    if prior and prior.fingerprint != checksum:
        raise DuplicateKey()
    return prior


def proposal_response(proposal, status=200):
    response = Response(proposal_data(proposal), status=status)
    response["ETag"] = f'"{proposal.revision}"'
    return response


class ProposalsView(TeamView):
    @extend_schema(request=SubmissionSerializer, responses={200: schema.Proposal, 201: schema.Proposal},
                   parameters=[OpenApiParameter("Idempotency-Key", str, OpenApiParameter.HEADER, required=True)])
    @transaction.atomic
    def post(self, request):
        locked_state()
        key, checksum = submission_key(request), fingerprint(request.data)
        prior = prior_submission(request, "create", key, checksum)
        if prior:
            return proposal_response(get_object_or_404(readable_proposals(request.user), pk=prior.proposal_id))
        data = validate_body(SubmissionSerializer, request.data)
        payload, company = proposal_payload(data["kind"], data["data"], request.user)
        proposal = Proposal.objects.create(
            author=request.user, kind=data["kind"], payload=payload, company=company,
        )
        Submission.objects.create(author=request.user, operation="create", key=key,
                                  fingerprint=checksum, proposal=proposal)
        audit(request.user, "proposal_submitted", proposal.pk)
        return proposal_response(proposal, 201)

    @extend_schema(operation_id="list_proposals", responses=schema.Proposal(many=True),
                   parameters=[OpenApiParameter("key", str)])
    def get(self, request):
        proposals = readable_proposals(request.user)
        if "key" in request.query_params:
            try:
                key = UUID(request.query_params["key"])
            except ValueError as error:
                raise ValidationError({"key": "Ожидается UUID."}) from error
            proposals = proposals.filter(submission__key=key)
        return Response([proposal_data(item) for item in proposals.distinct()[:250]])


class ProposalView(TeamView):
    @extend_schema(responses=schema.Proposal)
    def get(self, request, pk):
        return proposal_response(get_object_or_404(readable_proposals(request.user), pk=pk))


class ProposalEdit(TeamView):
    @extend_schema(request={"application/json": {"type": "object", "additionalProperties": True}}, responses=schema.Proposal, parameters=[
        OpenApiParameter("Idempotency-Key", str, OpenApiParameter.HEADER, required=True),
        OpenApiParameter("If-Match", str, OpenApiParameter.HEADER, required=True),
    ])
    @transaction.atomic
    def post(self, request, pk, action):
        locked_state()
        key, checksum = submission_key(request), fingerprint(request.data)
        operation = f"{action}/{pk}"
        proposal = get_object_or_404(readable_proposals(request.user), pk=pk)
        if prior_submission(request, operation, key, checksum):
            return proposal_response(proposal)
        if request.headers.get("If-Match") != f'"{proposal.revision}"':
            raise StaleRevision()
        if action == "withdraw" and proposal.status in {Proposal.Status.PENDING, Proposal.Status.CHANGES}:
            proposal.status = Proposal.Status.WITHDRAWN
            proposal.payload.pop("vector", None)
        elif action == "resubmit" and proposal.status == Proposal.Status.CHANGES:
            new_payload, company = proposal_payload(proposal.kind, request.data, request.user)
            proposal.payload, proposal.company = new_payload, company
            proposal.status = Proposal.Status.PENDING
        else:
            raise StaleRevision()
        proposal.revision += 1
        proposal.save()
        Submission.objects.create(author=request.user, operation=operation, key=key,
                                  fingerprint=checksum, proposal=proposal)
        audit(request.user, f"proposal_{action}", proposal.pk)
        return proposal_response(proposal)


class VoicesView(TeamView):
    @extend_schema(request=VoiceRequestSerializer, responses=schema.Voices)
    @transaction.atomic
    def post(self, request, operation):
        state = locked_state()
        user = User.objects.get(pk=request.user.pk)
        values = validate_body(VoiceRequestSerializer, request.data)
        company = get_object_or_404(visible_companies(user), pk=values["company_id"])
        samples = list(usable_samples().filter(
            contact__company=company, contact_id__in=values["contact_ids"], model_version=values["model_version"],
        ).select_related("contact")[:1000])
        entries = [profile_data(sample) | {"name": sample.contact.name} for sample in samples]
        if operation == "fetch":
            for entry, sample in zip(entries, samples, strict=True):
                entry["vector"] = sample.vector
        response = Response({"team_id": str(state.instance_id), "access_revision": user.access_revision,
                             "company_id": str(company.pk), "samples": entries})
        response["Cache-Control"] = "no-store"
        return response


def visible_voice_contacts(user):
    return Contact.objects.filter(company__in=visible_companies(user), active=True)


class VoicePublishingView(TeamView):
    @extend_schema(responses=inline_serializer("VoicePublishing", fields={
        "enabled": serializers.BooleanField(), "contacts": serializers.ListField(child=serializers.DictField()),
    }))
    @transaction.atomic
    def get(self, request):
        locked_state()
        if voice_api_mode() != "approved":
            return Response({"enabled": False, "contacts": []})
        contacts = visible_voice_contacts(request.user).select_related("company")
        development = settings.TEAM_VOICES_MODE == "development"
        eligible = set() if development else set(
            current_authorizations().filter(contact__in=contacts).values_list("contact_id", flat=True)
        )
        return Response({"enabled": True, "contacts": [
            contact_data(contact) | {"company": contact.company.name, "eligible": development or contact.pk in eligible}
            for contact in contacts
        ]})


class VoiceSampleView(TeamView):
    @extend_schema(request=VoiceUploadSerializer, responses={200: dict, 201: dict})
    @transaction.atomic
    def put(self, request, pk):
        state = locked_state()
        if voice_api_mode() != "approved":
            raise PermissionDenied("Публикация голосов выключена.")
        values = validate_body(VoiceUploadSerializer, request.data)
        contact = get_object_or_404(visible_voice_contacts(request.user).select_related("company"),
                                   pk=values.pop("contact_id"))
        prior = VoiceSample.objects.filter(pk=pk).first()
        if prior:
            if prior.author_id != request.user.pk or prior.contact_id != contact.pk:
                raise DuplicateKey()
            if not usable_samples().filter(pk=prior.pk).exists():
                raise PermissionDenied("Образец отозван или подтверждение истекло.", code="voice_inactive")
            if any(getattr(prior, key) != value for key, value in values.items()):
                raise DuplicateKey()
            return Response(profile_data(prior))
        evidence = None
        if settings.TEAM_VOICES_MODE != "development":
            evidence = current_authorizations().filter(contact=contact).order_by("-until", "pk").first()
            if evidence is None:
                raise PermissionDenied("Для контакта нужно действующее подтверждение.", code="voice_authorization")
        sample = VoiceSample.objects.create(pk=pk, contact=contact, authorization=evidence, author=request.user, **values)
        directory_event(state, contact.company, "profiles", sample.pk)
        audit(request.user, "voice_published", sample.pk)
        return Response(profile_data(sample), status=201)


class HealthView(APIView):
    authentication_classes = []
    permission_classes = []

    @extend_schema(responses=inline_serializer("Health", fields={"ready": serializers.BooleanField()}))
    def get(self, request):
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        return Response({"ready": True})
