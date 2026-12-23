"""Rattache tous les comptes existants a l'organisation Ascitech.

L'unicite de l'email et du nom d'utilisateur devient propre a chaque
organisation. La colonne est d'abord ajoutee vide, remplie, puis rendue
obligatoire : la migration passe sur une base deja peuplee.
"""

import django.db.models.deletion
from django.db import migrations, models


def attach_to_default(apps, schema_editor):
    Organization = apps.get_model('organizations', 'Organization')
    User = apps.get_model('users', 'User')
    default, _ = Organization.objects.get_or_create(slug='ascitech', defaults={'name': 'Ascitech'})
    User.objects.filter(organization__isnull=True).update(organization=default)


class Migration(migrations.Migration):
    dependencies = [
        ('users', '0002_alter_user_options'),
        ('organizations', '0001_initial'),
    ]

    operations = [
        migrations.AddField(
            model_name='user',
            name='organization',
            field=models.ForeignKey(
                null=True, on_delete=django.db.models.deletion.PROTECT, related_name='users',
                to='organizations.organization', verbose_name='Organisation',
            ),
        ),
        migrations.RunPython(attach_to_default, migrations.RunPython.noop),
        migrations.AlterField(
            model_name='user',
            name='organization',
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT, related_name='users',
                to='organizations.organization', verbose_name='Organisation',
            ),
        ),
        migrations.AlterField(model_name='user', name='email', field=models.EmailField(max_length=254)),
        migrations.AlterField(model_name='user', name='username', field=models.CharField(max_length=150)),
        migrations.AddConstraint(
            model_name='user',
            constraint=models.UniqueConstraint(fields=('organization', 'email'), name='user_email_per_organization'),
        ),
        migrations.AddConstraint(
            model_name='user',
            constraint=models.UniqueConstraint(fields=('organization', 'username'), name='user_username_per_organization'),
        ),
    ]
