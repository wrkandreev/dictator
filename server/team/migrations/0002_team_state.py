import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


def create_team_state(apps, schema_editor):
    apps.get_model("team", "TeamState").objects.using(schema_editor.connection.alias).get_or_create(pk=1)


class Migration(migrations.Migration):
    dependencies = [("team", "0001_initial"), ("knox", "0009_extend_authtoken_field"),]
    operations = [
        migrations.CreateModel(
            name='Device',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=100)),
                ('created', models.DateTimeField(auto_now_add=True)),
                ('token', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, to=settings.KNOX_TOKEN_MODEL)),
            ],
        ),
        migrations.RunPython(create_team_state, reverse_code=migrations.RunPython.noop),
    ]
