from dictator_desktop.glossary import DEFAULT_IT_GLOSSARY
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from team.models import Glossary, User
from team.operations import IT_GLOSSARY_ID, clean_glossary, glossary_by_name, locked_state, publish_glossary


class Command(BaseCommand):
    help = "Публикует встроенные IT-термины как первый общий IT-словарь."

    @transaction.atomic
    def handle(self, *args, **options):
        state = locked_state()
        if Glossary.objects.filter(pk=IT_GLOSSARY_ID).exists():
            self.stdout.write("IT-словарь уже добавлен.")
            return
        actor = User.objects.filter(is_active=True, is_superuser=True).order_by("pk").first()
        if actor is None:
            raise CommandError("Для журнала публикации нужна учётная запись администратора.")
        snapshot = clean_glossary(DEFAULT_IT_GLOSSARY.read_bytes())
        if glossary_by_name(snapshot["name"]):
            raise CommandError("Словарь с таким названием уже есть в каталоге.")
        glossary = Glossary.objects.create(id=IT_GLOSSARY_ID, name=snapshot["name"])
        revision = publish_glossary(state, actor, snapshot, 0, glossary=glossary)
        self.stdout.write(self.style.SUCCESS(f"Опубликовано терминов: {len(snapshot['terms'])}, версия {revision}."))
