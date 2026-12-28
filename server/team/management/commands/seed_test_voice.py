from dictator_desktop.speakers import EMBEDDING_VERSION
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from team.models import Company, Contact, User, VoiceSample
from team.operations import audit, directory_event, locked_state


class Command(BaseCommand):
    help = "Create a synthetic profile and grant an existing test user access."

    def add_arguments(self, parser):
        parser.add_argument("username")

    @transaction.atomic
    def handle(self, *args, **options):
        if settings.TEAM_VOICES_MODE != "test":
            raise CommandError("The test voices mode must be explicitly enabled.")
        user = User.objects.filter(username=options["username"], is_active=True).first()
        if user is None:
            raise CommandError("Create the test account first.")
        state = locked_state()
        company, _ = Company.objects.get_or_create(name="Тестовая компания Dictator")
        company.members.add(user)
        contact, _ = Contact.objects.get_or_create(company=company, name="Тестовый участник")
        sample, _ = VoiceSample.objects.get_or_create(
            contact=contact, synthetic=True, active=True, model_version=EMBEDDING_VERSION,
            defaults={"vector": [1.0, *([0.0] * 191)], "duration_ms": 10_000},
        )
        user.access_revision += 1
        user.save(update_fields=["access_revision"])
        for kind, item in (("companies", company), ("contacts", contact), ("profiles", sample)):
            directory_event(state, company, kind, item.pk)
        audit(user, "synthetic_sample_created", sample.pk)
        self.stdout.write(str(sample.pk))
