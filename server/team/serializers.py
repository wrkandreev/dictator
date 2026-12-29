import json
import math
import unicodedata

from dictator_desktop.speakers import EMBEDDING_VERSION
from rest_framework import serializers


class LoginSerializer(serializers.Serializer):
    username = serializers.CharField(max_length=150)
    password = serializers.CharField(max_length=1024, trim_whitespace=False, write_only=True)
    device = serializers.CharField(max_length=100, default="Dictator")


class PasswordSerializer(LoginSerializer):
    new_password = serializers.CharField(max_length=1024, trim_whitespace=False, write_only=True)


class SubmissionSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=["term", "directory", "voice"])
    data = serializers.DictField()


class DirectorySerializer(serializers.Serializer):
    company_id = serializers.UUIDField(required=False)
    company_name = serializers.CharField(max_length=160, required=False)
    name = serializers.CharField(max_length=80, required=False)
    role = serializers.CharField(max_length=100, default="", allow_blank=True)

    def validate(self, attrs):
        if ("company_id" in attrs) == ("company_name" in attrs):
            raise serializers.ValidationError("Выберите существующую компанию или введите новую.")
        if "name" not in attrs and ("company_id" in attrs or attrs["role"]):
            raise serializers.ValidationError("Укажите контакт.")
        for field in ("name", "role", "company_name"):
            if any(unicodedata.category(char).startswith("C") for char in attrs.get(field, "")):
                raise serializers.ValidationError({field: "Укажите значение одной строкой."})
        return attrs


class CompanyCreateSerializer(DirectorySerializer):
    company_id = name = role = None
    company_name = serializers.CharField(max_length=160)

    def validate(self, attrs):
        if any(unicodedata.category(char).startswith("C") for char in attrs["company_name"]):
            raise serializers.ValidationError("Укажите название компании одной строкой.")
        return attrs


class ContactCreateSerializer(DirectorySerializer):
    name = serializers.CharField(max_length=80)


class VoiceUploadSerializer(serializers.Serializer):
    contact_id = serializers.UUIDField()
    model_version = serializers.ChoiceField(choices=[EMBEDDING_VERSION])
    duration_ms = serializers.IntegerField(min_value=8000, max_value=30_000)
    vector = serializers.ListField(child=serializers.FloatField(), min_length=192, max_length=192)

    def validate_vector(self, value):
        if not all(math.isfinite(x) and abs(x) <= 1.01 for x in value) or not .98 <= sum(
            x * x for x in value
        ) <= 1.02:
            raise serializers.ValidationError("Ожидается нормированный вектор ECAPA.")
        return value


class VoiceSerializer(VoiceUploadSerializer):
    authorization_id = serializers.IntegerField(min_value=1, required=False)
    identified_by = serializers.CharField(max_length=250)


class VoiceRequestSerializer(serializers.Serializer):
    company_id = serializers.UUIDField()
    contact_ids = serializers.ListField(child=serializers.UUIDField(), max_length=100, allow_empty=False)
    model_version = serializers.ChoiceField(choices=[EMBEDDING_VERSION])


def validate_body(serializer, data):
    if isinstance(data, dict) and set(data) - set(serializer().fields):
        raise serializers.ValidationError("Запрос содержит неподдерживаемые поля.")
    parser = serializer(data=data)
    parser.is_valid(raise_exception=True)
    return parser.validated_data


def proposal_data(proposal):
    data = {k: v for k, v in proposal.payload.items() if k != "vector"}
    if proposal.kind == "voice":
        data.pop("authorization_id", None)
    return {"id": str(proposal.pk), "kind": proposal.kind, "data": data, "status": proposal.status,
            "revision": proposal.revision, "comment": proposal.comment, "outcome": proposal.outcome}


def plain_json(value):
    return json.loads(json.dumps(value, default=str, ensure_ascii=False, allow_nan=False))
