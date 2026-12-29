import json
from datetime import timedelta

from django import forms
from django.conf import settings
from django.contrib import admin, messages
from django.contrib.admin.forms import AdminAuthenticationForm
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.forms import AdminPasswordChangeForm, PasswordChangeForm
from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.core.exceptions import ValidationError as FormError
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path, reverse
from django.utils import timezone
from rest_framework.exceptions import APIException, Throttled, ValidationError

from .models import (
    Audit,
    Authorization,
    Company,
    Contact,
    Device,
    Glossary,
    GlossaryRevision,
    ImportDraft,
    Proposal,
    User,
    VoiceSample,
)
from .operations import (
    MAX_IMPORT_BYTES,
    StaleRevision,
    audit,
    change_access,
    clean_glossary,
    default_glossary,
    directory_event,
    glossary_at,
    glossary_diff,
    locked_state,
    merge_glossary,
    preview_import,
    proposal_authorization,
    publish_glossary,
    resolve_aliases,
    revoke_samples,
    voice_api_mode,
)
from .security import reserve_attempt
from .serializers import (
    DirectorySerializer,
    VoiceSerializer,
    proposal_data,
    validate_body,
)


class AdminLogin(AdminAuthenticationForm):
    def clean(self):
        try:
            reserve_attempt(self.request, self.cleaned_data.get("username", ""))
        except Throttled as error:
            raise FormError("Слишком много попыток. Попробуйте позже.") from error
        return super().clean()


class ResetUserPassword(AdminPasswordChangeForm):
    def save(self, commit=True):
        self.user.must_change_password = True
        return super().save(commit=commit)


class ChangeOwnPassword(PasswordChangeForm):
    def save(self, commit=True):
        self.user.must_change_password = False
        return super().save(commit=commit)


class TeamAdminSite(admin.AdminSite):
    site_header = "Dictator · Тензум"
    site_title = "Dictator · Тензум"
    index_title = "Управление командой"
    site_url = None
    login_form = AdminLogin

    def password_change(self, request, extra_context=None):
        from django.contrib.auth.views import PasswordChangeView

        context = self.each_context(request)
        context.update(extra_context or {})
        return PasswordChangeView.as_view(
            form_class=ChangeOwnPassword, success_url=reverse("admin:password_change_done"),
            extra_context=context,
        )(request)


team_admin = TeamAdminSite()


@admin.register(User, site=team_admin)
class AccountAdmin(UserAdmin):
    change_password_form = ResetUserPassword
    fieldsets = UserAdmin.fieldsets + (("Команда", {"fields": ("must_change_password", "yandex_id")}),)
    list_display = ("username", "first_name", "last_name", "is_staff", "is_active", "must_change_password")
    actions = ("block_accounts",)
    verbose_name_plural = "Пользователи"

    def get_form(self, request, obj=None, **kwargs):
        if not request.user.is_superuser and obj and obj.is_superuser:
            raise DjangoPermissionDenied()
        return super().get_form(request, obj, **kwargs)

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and (
            request.user.is_superuser or obj is None or not obj.is_superuser
        )

    def has_delete_permission(self, request, obj=None):
        return False

    def get_fieldsets(self, request, obj=None):
        sections = super().get_fieldsets(request, obj)
        if request.user.is_superuser or obj is None:
            return sections
        return tuple((name, {**props, "fields": tuple(
            field for field in props["fields"]
            if field not in {"is_superuser", "groups", "user_permissions", "is_staff", "yandex_id"}
        )}) for name, props in sections)

    def save_model(self, request, obj, form, change):
        if not change:
            obj.must_change_password = True
        if obj.pk == request.user.pk and not obj.is_active:
            raise DjangoPermissionDenied()
        super().save_model(request, obj, form, change)
        audit(request.user, "account_changed" if change else "account_created", obj.pk)

    @admin.action(description="Отключить выбранные учётные записи")
    def block_accounts(self, request, queryset):
        for account in queryset.exclude(pk=request.user.pk):
            if self.has_change_permission(request, account):
                account.is_active = False
                account.save(update_fields=["is_active"])
                audit(request.user, "account_blocked", account.pk)


@admin.register(Device, site=team_admin)
class DeviceAdmin(admin.ModelAdmin):
    list_display = ("name", "account", "yandex", "created", "expires")
    actions = ("revoke",)
    readonly_fields = ("name", "account", "yandex", "created", "expires")
    fields = readonly_fields

    @admin.display(description="Пользователь")
    def account(self, obj):
        return obj.token.user

    @admin.display(description="Истекает")
    def expires(self, obj):
        return obj.token.expiry

    @admin.action(description="Отозвать сеансы")
    def revoke(self, request, queryset):
        for device in queryset.select_related("token__user"):
            if device.token.user.is_superuser and not request.user.is_superuser:
                continue
            audit(request.user, "session_revoked", device.token.token_key)
            device.token.delete()

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class ReadOnly(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_readonly_fields(self, request, obj=None):
        return tuple(field.name for field in self.model._meta.fields)


class ImportForm(forms.Form):
    file = forms.FileField(label="Словарь JSON v1")
    glossary = forms.ModelChoiceField(label="Куда загрузить", queryset=Glossary.objects.all(), required=False,
                                      empty_label="По названию из JSON")
    mode = forms.ChoiceField(label="Режим", choices=[("merge", "Дополнить"), ("replace", "Заменить целиком")])


def error_notice(site, request, error):
    if isinstance(error.detail, dict):
        text = " · ".join(f"{key} — {' '.join(map(str, v)) if isinstance(v, list) else v}"
                          for key, v in error.detail.items())
    else:
        text = str(error.detail)
    site.message_user(request, text, level=messages.ERROR)


@admin.register(GlossaryRevision, site=team_admin)
class GlossaryAdmin(ReadOnly):
    list_display = ("glossary", "revision", "actor", "created")
    list_filter = ("glossary",)
    change_list_template = "team/glossary_list.html"
    change_form_template = "team/glossary_detail.html"

    def get_urls(self):
        return [
            path("import/", self.admin_site.admin_view(self.import_file), name="team_glossary_import"),
            path("template/", self.admin_site.admin_view(self.sample), name="team_glossary_template"),
            path("import/<uuid:pk>/", self.admin_site.admin_view(self.confirm), name="team_glossary_confirm"),
            path("restore/<int:revision>/", self.admin_site.admin_view(self.restore), name="team_glossary_restore"),
        ] + super().get_urls()

    def operation_allowed(self, request):
        if not self.has_change_permission(request):
            raise DjangoPermissionDenied()

    def sample(self, request):
        from django.http import JsonResponse
        self.operation_allowed(request)
        response = JsonResponse({"version": 1, "name": "Тензум", "terms": [
            {"term": "Тензум", "variants": ["тен зум"], "exact_only": True},
        ]}, json_dumps_params={"ensure_ascii": False, "indent": 2})
        response["Content-Disposition"] = 'attachment; filename="tenzum-glossary-v1.json"'
        return response

    def import_file(self, request):
        self.operation_allowed(request)
        form = ImportForm(request.POST or None, request.FILES or None)
        if request.method == "POST" and form.is_valid():
            try:
                raw = form.cleaned_data["file"].read(MAX_IMPORT_BYTES + 1)
                draft = preview_import(request.user, raw, form.cleaned_data["mode"], form.cleaned_data["glossary"])
            except ValidationError as error:
                error_notice(self, request, error)
            else:
                return redirect("admin:team_glossary_confirm", draft.pk)
        return render(request, "team/import.html", {**self.admin_site.each_context(request), "form": form})

    @transaction.atomic
    def confirm(self, request, pk):
        self.operation_allowed(request)
        state = locked_state()
        draft = get_object_or_404(ImportDraft, pk=pk, actor=request.user,
                                  created__gte=timezone.now() - timedelta(hours=24))
        current_revision = draft.glossary.revision if draft.glossary_id else 0
        if request.method == "POST":
            if "cancel" in request.POST:
                draft.delete()
                return redirect("admin:team_glossaryrevision_changelist")
            try:
                if draft.base_revision != current_revision:
                    # A merged snapshot contains the previous base. Re-import the file
                    # to avoid overwriting another editor's newly published changes.
                    raise StaleRevision()
                if "resolve" in request.POST:
                    conflicts = draft.changes["conflicts"]
                    choices = [request.POST.get(f"conflict_{index}", "") for index in range(len(conflicts))]
                    draft.snapshot = resolve_aliases(draft.snapshot, conflicts, choices)
                    draft.changes.update(glossary_diff(glossary_at(draft.base_revision), draft.snapshot))
                    draft.save(update_fields=["snapshot", "changes"])
                    return redirect("admin:team_glossary_confirm", draft.pk)
                if any(draft.changes[k] for k in ("changed", "removed", "conflicts")) and not request.POST.get("confirmed"):
                    raise ValidationError("Подтвердите изменения после просмотра.")
                revision = publish_glossary(state, request.user, draft.snapshot, draft.base_revision,
                                            glossary=draft.glossary)
            except APIException as error:
                error_notice(self, request, error)
            else:
                draft.delete()
                self.message_user(request, f"Действующая версия — {revision}.")
                return redirect("admin:team_glossaryrevision_changelist")
        return render(request, "team/preview.html", {
            **self.admin_site.each_context(request), "draft": draft, "changes": draft.changes,
            "stale": draft.base_revision != current_revision,
        })

    @transaction.atomic
    def restore(self, request, revision):
        self.operation_allowed(request)
        if request.method != "POST":
            from django.http import HttpResponseNotAllowed
            return HttpResponseNotAllowed(["POST"])
        locked_state()
        old = get_object_or_404(GlossaryRevision, revision=revision)
        current = old.glossary.revision
        draft = ImportDraft.objects.create(actor=request.user, base_revision=current, glossary=old.glossary,
                                           snapshot=old.snapshot, changes=glossary_diff(
                                               glossary_at(current), old.snapshot,
                                           ), mode="restore")
        return redirect("admin:team_glossary_confirm", draft.pk)


@admin.register(Company, site=team_admin)
class CompanyAdmin(admin.ModelAdmin):
    list_display = ("name", "active")
    search_fields = ("name",)
    filter_horizontal = ("members",)

    def has_delete_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        state = locked_state()
        was_active = Company.objects.filter(pk=obj.pk, active=True).exists()
        super().save_model(request, obj, form, change)
        if change and was_active != obj.active:
            change_access(obj)
            if not obj.active:
                revoke_samples(state, VoiceSample.objects.filter(contact__company=obj), request.user)
        directory_event(state, obj, "companies", obj.pk, deleted=not obj.active)
        audit(request.user, "company_changed", obj.pk)

    def save_related(self, request, form, formsets, change):
        company = form.instance
        old = set(company.members.values_list("pk", flat=True))
        super().save_related(request, form, formsets, change)
        new = set(company.members.values_list("pk", flat=True))
        if old != new:
            change_access(company, old ^ new)
            audit(request.user, "company_access_changed", company.pk)


@admin.register(Contact, site=team_admin)
class ContactAdmin(admin.ModelAdmin):
    list_display = ("name", "company", "role", "active")
    autocomplete_fields = ("company",)
    search_fields = ("name", "role", "company__name")

    def has_delete_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        state = locked_state()
        prior = Contact.objects.filter(pk=obj.pk).select_related("company").first()
        if prior and (prior.company_id != obj.company_id or prior.active != obj.active):
            revoke_samples(state, VoiceSample.objects.filter(contact=prior), request.user)
            change_access(prior.company)
            change_access(obj.company)
            if prior.company_id != obj.company_id:
                directory_event(state, prior.company, "contacts", obj.pk, deleted=True)
        super().save_model(request, obj, form, change)
        directory_event(state, obj.company, "contacts", obj.pk, deleted=not obj.active)
        audit(request.user, "contact_changed", obj.pk)


@admin.register(Authorization, site=team_admin)
class AuthorizationAdmin(admin.ModelAdmin):
    list_display = ("id", "contact", "until", "active")
    autocomplete_fields = ("contact",)

    def has_module_permission(self, request):
        return settings.TEAM_VOICES_MODE != "development" and super().has_module_permission(request)

    def get_readonly_fields(self, request, obj=None):
        return ("contact",) if obj else ()

    def has_delete_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        state = locked_state()
        super().save_model(request, obj, form, change)
        if not obj.active or obj.until <= timezone.now():
            revoke_samples(state, VoiceSample.objects.filter(authorization=obj), request.user)
        audit(request.user, "voice_authorization_changed", obj.pk)


@admin.register(VoiceSample, site=team_admin)
class VoiceAdmin(ReadOnly):
    fields = ("contact", "authorization", "author", "model_version", "duration_ms", "synthetic", "active", "created")
    list_display = ("contact", "author", "duration_ms", "active", "synthetic")
    actions = ("revoke",)

    @admin.action(description="Отозвать выбранные образцы")
    @transaction.atomic
    def revoke(self, request, queryset):
        revoke_samples(locked_state(), queryset, request.user)


class DecisionForm(forms.Form):
    revision = forms.IntegerField(widget=forms.HiddenInput)
    action = forms.ChoiceField(label="Решение", choices=[("publish", "Опубликовать"),
                                                        ("changes", "Вернуть на уточнение"),
                                                        ("reject", "Отклонить")])
    data = forms.CharField(label="Публикуемые поля", widget=forms.Textarea(attrs={"rows": 8}), required=False)
    glossary = forms.ModelChoiceField(label="Словарь", queryset=Glossary.objects.all(), required=False,
                                     empty_label="Тензум по умолчанию")
    existing_company = forms.ModelChoiceField(label="Объединить с существующей компанией",
                                              queryset=Company.objects.filter(active=True), required=False)
    existing_contact = forms.ModelChoiceField(label="Связать с существующим контактом",
                                              queryset=Contact.objects.filter(active=True), required=False)
    comment = forms.CharField(label="Комментарий", max_length=1000, required=False)


def publish_directory(state, actor, proposal, data, existing_company, existing_contact):
    values = validate_body(DirectorySerializer, data)
    company_id = values.get("company_id")
    if existing_company and company_id and existing_company.pk != company_id:
        raise ValidationError("Выбранная компания не совпадает с заявкой.")
    company = existing_company or (get_object_or_404(Company, pk=company_id, active=True) if company_id else None)
    if company is None:
        company = Company.objects.create(name=values["company_name"])
        company.members.add(proposal.author)
        change_access(company)
        directory_event(state, company, "companies", company.pk)
    if existing_contact and existing_contact.company_id != company.pk:
        raise ValidationError("Выбранный контакт относится к другой компании.")
    if not visible_author_company(proposal, company):
        raise ValidationError("Автору требуется разрешение на выбранную компанию. Обновите права и повторите.")
    contact = existing_contact
    if not contact and "name" in values:
        contact = Contact.objects.create(company=company, name=values["name"], role=values["role"])
        directory_event(state, company, "contacts", contact.pk)
    audit(actor, "directory_published", company.pk)
    proposal.company = company
    return {"company_id": str(company.pk), "contact_id": str(contact.pk) if contact else None}


def visible_author_company(proposal, company):
    return proposal.author.is_staff or company.members.filter(pk=proposal.author_id).exists()


def publish_voice(state, proposal):
    values = validate_body(VoiceSerializer, proposal.payload)
    contact = get_object_or_404(Contact, pk=values["contact_id"], active=True, company__active=True)
    if voice_api_mode() != "approved" or not visible_author_company(proposal, contact.company):
        raise ValidationError("Проверьте доступ к компании и режим публикации голосов.")
    evidence = proposal_authorization(contact, values)
    sample = VoiceSample.objects.create(contact=contact, authorization=evidence, model_version=values["model_version"],
                                       duration_ms=values["duration_ms"], vector=values["vector"])
    directory_event(state, contact.company, "profiles", sample.pk)
    return {"sample_id": str(sample.pk), "contact_id": str(contact.pk)}


@admin.register(Proposal, site=team_admin)
class ProposalAdmin(ReadOnly):
    list_display = ("kind", "status", "author", "company", "created")
    list_filter = ("kind", "status")
    exclude = ("payload",)
    change_form_template = "team/proposal_detail.html"

    def get_urls(self):
        return [path("review/<uuid:pk>/", self.admin_site.admin_view(self.review), name="team_proposal_review")
                ] + super().get_urls()

    @transaction.atomic
    def review(self, request, pk):
        if not self.has_change_permission(request):
            raise DjangoPermissionDenied()
        state = locked_state()
        proposal = get_object_or_404(Proposal, pk=pk)
        public = proposal_data(proposal)
        form = DecisionForm(request.POST or None, initial={
            "revision": proposal.revision, "data": json.dumps(public["data"], ensure_ascii=False, indent=2),
        })
        if proposal.kind != Proposal.Kind.DIRECTORY:
            del form.fields["existing_company"], form.fields["existing_contact"]
        if proposal.kind != Proposal.Kind.TERM:
            del form.fields["glossary"]
        if proposal.kind == Proposal.Kind.VOICE:
            del form.fields["data"]
        if request.method == "POST" and form.is_valid():
            try:
                with transaction.atomic():
                    self.decide(request.user, state, proposal, form.cleaned_data)
            except (APIException, ValueError, RecursionError) as error:
                if isinstance(error, APIException):
                    error_notice(self, request, error)
                else:
                    self.message_user(request, "Проверьте формат JSON.", level=messages.ERROR)
            else:
                self.message_user(request, "Решение сохранено.")
                return redirect("admin:team_proposal_changelist")
        current = None
        if proposal.kind == Proposal.Kind.TERM:
            current = next((term for term in glossary_at(default_glossary().revision)["terms"]
                            if term["term"].casefold() == proposal.payload["term"].casefold()), None)
        return render(request, "team/review.html", {
            **self.admin_site.each_context(request), "form": form, "proposal": proposal, "current": current,
            "payload": public["data"], "evidence": proposal.payload.get("authorization_id"),
            "pending": proposal.status == Proposal.Status.PENDING,
        })

    @staticmethod
    def decide(actor, state, proposal, decision):
        if proposal.revision != decision["revision"] or proposal.status != Proposal.Status.PENDING:
            raise StaleRevision()
        action = decision["action"]
        if action == "publish":
            if proposal.kind == Proposal.Kind.VOICE:
                proposal.outcome = publish_voice(state, proposal)
            else:
                data = json.loads(decision["data"])
                if proposal.kind == Proposal.Kind.TERM:
                    glossary = decision.get("glossary") or default_glossary()
                    old = glossary_at(glossary.revision)
                    incoming = clean_glossary(json.dumps({"version": 1, "name": "Тензум", "terms": [data]}).encode())
                    revision = publish_glossary(state, actor, merge_glossary(old, incoming), glossary.revision,
                                                glossary=glossary)
                    proposal.outcome = {"glossary_revision": revision}
                else:
                    proposal.outcome = publish_directory(state, actor, proposal, data, decision["existing_company"],
                                                         decision["existing_contact"])
            proposal.status = Proposal.Status.PUBLISHED
        elif action == "reject":
            proposal.status = Proposal.Status.REJECTED
        else:
            proposal.status = Proposal.Status.CHANGES
        if proposal.kind == Proposal.Kind.VOICE:
            proposal.payload.pop("vector", None)
        proposal.comment = decision["comment"]
        proposal.revision += 1
        proposal.save()
        audit(actor, f"proposal_{proposal.status}", proposal.pk)


@admin.register(Audit, site=team_admin)
class AuditAdmin(ReadOnly):
    list_display = ("created", "actor", "action", "entity")
    list_filter = ("action",)
