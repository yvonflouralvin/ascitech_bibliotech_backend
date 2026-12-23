from django.db import migrations, models


def create_default(apps, schema_editor):
    Organization = apps.get_model('organizations', 'Organization')
    Organization.objects.get_or_create(slug='ascitech', defaults={'name': 'Ascitech'})


class Migration(migrations.Migration):
    initial = True
    dependencies = []

    operations = [
        migrations.CreateModel(
            name='Organization',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=150, unique=True, verbose_name='Nom')),
                ('slug', models.SlugField(max_length=60, unique=True, verbose_name='Code')),
                ('is_active', models.BooleanField(default=True, verbose_name='Active')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
            ],
            options={'ordering': ['name'], 'verbose_name': 'Organisation', 'verbose_name_plural': 'Organisations'},
        ),
        migrations.RunPython(create_default, migrations.RunPython.noop),
    ]
