"""Rattache livres, classes et domaines existants a l'organisation Ascitech.

Les noms de classe et de domaine, et les codes de domaine, deviennent uniques
par organisation (deux
etablissements peuvent avoir chacun une « 6e A »).
"""

import django.db.models.deletion
from django.db import migrations, models

MODELS = ('book', 'class', 'category')
RELATED = {'book': 'books', 'class': 'classes', 'category': 'categories'}


def attach_to_default(apps, schema_editor):
    Organization = apps.get_model('organizations', 'Organization')
    default, _ = Organization.objects.get_or_create(slug='ascitech', defaults={'name': 'Ascitech'})
    for name in MODELS:
        apps.get_model('school', name).objects.filter(organization__isnull=True).update(organization=default)


def fk(model, nullable):
    options = dict(
        on_delete=django.db.models.deletion.PROTECT, related_name=RELATED[model],
        to='organizations.organization', verbose_name='Organisation',
    )
    if nullable:
        options['null'] = True
    return models.ForeignKey(**options)


class Migration(migrations.Migration):
    dependencies = [
        ('school', '0015_book_cover_image'),
        ('organizations', '0001_initial'),
    ]

    operations = [
        *[migrations.AddField(model_name=m, name='organization', field=fk(m, True)) for m in MODELS],
        migrations.RunPython(attach_to_default, migrations.RunPython.noop),
        *[migrations.AlterField(model_name=m, name='organization', field=fk(m, False)) for m in MODELS],
        migrations.AlterField(model_name='class', name='name', field=models.CharField(max_length=100)),
        migrations.AlterField(model_name='category', name='name', field=models.CharField(max_length=120, verbose_name='Nom')),
        migrations.AlterField(model_name='category', name='slug', field=models.SlugField(blank=True, max_length=140)),
        migrations.AddConstraint(
            model_name='category',
            constraint=models.UniqueConstraint(fields=('organization', 'slug'), name='category_slug_per_organization'),
        ),
        migrations.AddConstraint(
            model_name='class',
            constraint=models.UniqueConstraint(fields=('organization', 'name'), name='class_name_per_organization'),
        ),
        migrations.AddConstraint(
            model_name='category',
            constraint=models.UniqueConstraint(fields=('organization', 'name'), name='category_name_per_organization'),
        ),
    ]
