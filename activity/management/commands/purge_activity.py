"""Efface les sessions d'activite plus anciennes que la duree de conservation.

La politique de confidentialite annonce 24 mois au plus : lancer cette
commande regulierement (tache planifiee quotidienne ou hebdomadaire).
"""

import datetime

from django.core.management.base import BaseCommand
from django.utils import timezone

from activity.models import ActivitySession


class Command(BaseCommand):
    help = "Supprime l'activite de lecture plus ancienne que --months mois (24 par defaut)."

    def add_arguments(self, parser):
        parser.add_argument('--months', type=int, default=24)
        parser.add_argument('--dry-run', action='store_true', help='Compter sans supprimer.')

    def handle(self, *args, months, dry_run, **options):
        limit = timezone.now() - datetime.timedelta(days=30 * max(months, 1))
        old = ActivitySession.objects.filter(started_at__lt=limit)
        count = old.count()
        if not dry_run:
            old.delete()
        verb = 'à supprimer' if dry_run else 'supprimées'
        self.stdout.write(f"{count} session(s) antérieure(s) au {limit:%d/%m/%Y} {verb}.")
