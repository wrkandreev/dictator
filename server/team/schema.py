from rest_framework import serializers


class Counts(serializers.Serializer):
    revision = serializers.IntegerField(min_value=0)


class GlossaryState(Counts):
    changed_terms = serializers.IntegerField()
    added = serializers.IntegerField()
    changed = serializers.IntegerField()
    removed = serializers.IntegerField()


class DirectoryState(Counts):
    changed_contacts = serializers.IntegerField()


class State(serializers.Serializer):
    team_id = serializers.UUIDField()
    team_name = serializers.CharField()
    user_id = serializers.CharField()
    username = serializers.CharField()
    access_revision = serializers.IntegerField()
    glossary_catalog = serializers.IntegerField(min_value=0)
    glossary = GlossaryState()
    directory = DirectoryState()
    voices_mode = serializers.ChoiceField(choices=("drafts_only", "test", "approved"))


class Term(serializers.Serializer):
    term = serializers.CharField()
    variants = serializers.ListField(child=serializers.CharField())
    description = serializers.CharField(required=False)
    sources = serializers.ListField(child=serializers.URLField(), required=False)
    ambiguous = serializers.BooleanField(required=False)
    exact_only = serializers.BooleanField(required=False)


class GlossarySnapshot(serializers.Serializer):
    version = serializers.IntegerField(min_value=1, max_value=1)
    name = serializers.CharField()
    terms = Term(many=True)


class Glossary(serializers.Serializer):
    revision = serializers.IntegerField()
    snapshot = GlossarySnapshot()


class GlossarySummary(Counts):
    id = serializers.SlugField()
    name = serializers.CharField()
    term_count = serializers.IntegerField(min_value=0)


class GlossaryCatalog(Counts):
    glossaries = GlossarySummary(many=True)


class Directory(serializers.Serializer):
    full = serializers.BooleanField()
    from_revision = serializers.IntegerField()
    to_revision = serializers.IntegerField()
    access_revision = serializers.IntegerField()
    upserts = serializers.DictField(child=serializers.ListField(child=serializers.DictField()))
    deleted_ids = serializers.DictField(child=serializers.ListField(child=serializers.UUIDField()))


class Proposal(serializers.Serializer):
    id = serializers.UUIDField()
    kind = serializers.ChoiceField(choices=("term", "directory", "voice"))
    data = serializers.DictField()
    status = serializers.ChoiceField(choices=("pending", "changes", "published", "rejected", "withdrawn"))
    revision = serializers.IntegerField()
    comment = serializers.CharField()
    outcome = serializers.DictField()


class VoiceSample(serializers.Serializer):
    id = serializers.UUIDField()
    contact_id = serializers.UUIDField()
    model_version = serializers.CharField()
    name = serializers.CharField()
    vector = serializers.ListField(child=serializers.FloatField(), required=False)


class Voices(serializers.Serializer):
    team_id = serializers.UUIDField()
    company_id = serializers.UUIDField()
    access_revision = serializers.IntegerField()
    samples = VoiceSample(many=True)
