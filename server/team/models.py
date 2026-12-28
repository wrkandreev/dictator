from uuid import uuid4

from django.contrib.auth.models import AbstractUser
from django.db import models, transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac


class User(AbstractUser):
    must_change_password = models.BooleanField("Требуется смена пароля", default=False)
    auth_revision = models.PositiveIntegerField(default=0, editable=False)
    access_revision = models.PositiveBigIntegerField(default=0, editable=False)

    def _get_session_auth_hash(self, secret=None):
        value = f"{self.password}:{self.auth_revision}"
        return salted_hmac("dictator.team.User.session", value, secret=secret, algorithm="sha256").hexdigest()

    @transaction.atomic
    def save(self, *args, **kwargs):
        if self.pk:
            prior = User.objects.select_for_update().filter(pk=self.pk).first()
            fields = kwargs.get("update_fields")
            if prior:
                changed = {name for name in ("password", "is_active", "is_staff")
                           if (fields is None or name in fields) and getattr(prior, name) != getattr(self, name)}
                revision_fields = set()
                if changed & {"password", "is_active"}:
                    self.auth_revision = prior.auth_revision + 1
                    self.auth_token_set.all().delete()
                    revision_fields.add("auth_revision")
                if changed & {"is_active", "is_staff"}:
                    self.access_revision = prior.access_revision + 1
                    revision_fields.add("access_revision")
                elif fields is None:
                    self.access_revision = prior.access_revision
                if fields is not None:
                    kwargs["update_fields"] = {*fields, *revision_fields}
        super().save(*args, **kwargs)


class Device(models.Model):
    token = models.OneToOneField("knox.AuthToken", on_delete=models.CASCADE)
    name = models.CharField(max_length=100)
    created = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name


class LoginAttempts(models.Model):
    key = models.CharField(max_length=255, primary_key=True)
    count = models.PositiveSmallIntegerField(default=0)
    since = models.DateTimeField(default=timezone.now)


class TeamState(models.Model):
    instance_id = models.UUIDField(default=uuid4, editable=False)
    glossary_revision = models.PositiveBigIntegerField(default=0)
    directory_revision = models.PositiveBigIntegerField(default=0)


class Glossary(models.Model):
    id = models.SlugField(primary_key=True, max_length=40)
    name = models.CharField(max_length=160)
    revision = models.PositiveBigIntegerField(default=0)
    term_count = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["name", "id"]

    def __str__(self):
        return self.name


class GlossaryRevision(models.Model):
    revision = models.PositiveBigIntegerField(unique=True)
    snapshot = models.JSONField()
    actor = models.ForeignKey(User, on_delete=models.PROTECT)
    glossary = models.ForeignKey(Glossary, on_delete=models.PROTECT, default="tenzum", verbose_name="Словарь")
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-revision"]
        verbose_name_plural = "Словари команды"


class ImportDraft(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    actor = models.ForeignKey(User, on_delete=models.CASCADE)
    glossary = models.ForeignKey(Glossary, null=True, on_delete=models.CASCADE)
    base_revision = models.PositiveBigIntegerField()
    snapshot = models.JSONField()
    changes = models.JSONField()
    mode = models.CharField(max_length=12)
    created = models.DateTimeField(auto_now_add=True)


class Company(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    name = models.CharField("Название", max_length=160)
    members = models.ManyToManyField(User, blank=True, verbose_name="Кому доступно")
    active = models.BooleanField("Активна", default=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "Компании"

    def __str__(self):
        return self.name


class Contact(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    company = models.ForeignKey(Company, on_delete=models.PROTECT, verbose_name="Компания")
    name = models.CharField("Имя", max_length=80)
    role = models.CharField("Роль или отдел", max_length=100, blank=True)
    active = models.BooleanField("Активен", default=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "Контакты"

    def __str__(self):
        return f"{self.name} · {self.company.name}"


class Authorization(models.Model):
    contact = models.ForeignKey(Contact, on_delete=models.PROTECT, verbose_name="Контакт")
    reference = models.CharField("Подтверждение", max_length=160)
    until = models.DateTimeField("Действует до")
    active = models.BooleanField("Активно", default=True)

    class Meta:
        verbose_name_plural = "Основания для обработки голоса"


class VoiceSample(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    contact = models.ForeignKey(Contact, related_name="samples", on_delete=models.PROTECT)
    authorization = models.ForeignKey(Authorization, null=True, on_delete=models.PROTECT)
    author = models.ForeignKey(User, null=True, on_delete=models.PROTECT, verbose_name="Добавил")
    model_version = models.CharField(max_length=80)
    duration_ms = models.PositiveIntegerField()
    vector = models.JSONField(null=True)
    synthetic = models.BooleanField(default=False)
    active = models.BooleanField(default=True)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name_plural = "Образцы голосов"


class DirectoryChange(models.Model):
    revision = models.PositiveBigIntegerField()
    company = models.ForeignKey(Company, on_delete=models.PROTECT)
    kind = models.CharField(max_length=12)
    item_id = models.UUIDField()
    deleted = models.BooleanField(default=False)

    class Meta:
        indexes = [models.Index(fields=["company", "revision"])]


class Proposal(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "На проверке"
        CHANGES = "changes", "Нужно уточнение"
        PUBLISHED = "published", "Опубликовано"
        REJECTED = "rejected", "Отклонено"
        WITHDRAWN = "withdrawn", "Отозвано"

    class Kind(models.TextChoices):
        TERM = "term", "Термин"
        DIRECTORY = "directory", "Компания и контакт"
        VOICE = "voice", "Голос"

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    author = models.ForeignKey(User, on_delete=models.PROTECT, verbose_name="Автор")
    kind = models.CharField("Тип", choices=Kind.choices, max_length=12)
    company = models.ForeignKey(Company, null=True, blank=True, on_delete=models.PROTECT)
    payload = models.JSONField()
    outcome = models.JSONField(default=dict, blank=True)
    status = models.CharField("Состояние", choices=Status.choices, max_length=12, default=Status.PENDING)
    revision = models.PositiveIntegerField(default=1)
    comment = models.CharField("Комментарий", max_length=1000, blank=True)
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created"]
        verbose_name_plural = "Заявки"


class Submission(models.Model):
    author = models.ForeignKey(User, on_delete=models.CASCADE)
    operation = models.CharField(max_length=48)
    key = models.UUIDField()
    fingerprint = models.CharField(max_length=64)
    proposal = models.ForeignKey(Proposal, on_delete=models.CASCADE)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["author", "operation", "key"], name="team_submission_key")]


class Audit(models.Model):
    actor = models.ForeignKey(User, null=True, on_delete=models.SET_NULL)
    action = models.CharField(max_length=60)
    entity = models.CharField(max_length=60)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created"]
        verbose_name_plural = "Журнал"
