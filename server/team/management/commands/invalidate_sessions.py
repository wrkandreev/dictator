from django.contrib.sessions.models import Session
from django.core.management.base import BaseCommand
from django.db import transaction
from knox.models import get_token_model


class Command(BaseCommand):
    help = "Revoke all device tokens and web sessions after restoring a database."

    @transaction.atomic
    def handle(self, *args, **options):
        get_token_model().objects.all().delete()
        Session.objects.all().delete()
        self.stdout.write("Device tokens and web sessions revoked.")
