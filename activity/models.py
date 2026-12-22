import uuid

from django.conf import settings
from django.db import models


class ActivitySession(models.Model):
    """Periode d'utilisation continue d'une application par un utilisateur.

    Deux natures :

    - `app` : l'application est au premier plan (temps passe sur Bibliotech,
      presence en ligne) ;
    - `reading` : un livre est ouvert dans le lecteur. Ces sessions sont
      imbriquees dans une session `app`.

    L'identifiant est genere par le client : il renvoie la meme session a
    chaque battement (toutes les 30 s) et, hors connexion, la conserve pour
    l'envoyer plus tard. L'envoi est donc idempotent.

    `active_seconds` ne compte que le temps ou l'application etait visible :
    c'est la mesure de reference, pas `ended_at - started_at`.
    """

    KIND_APP = 'app'
    KIND_READING = 'reading'
    KIND_CHOICES = [(KIND_APP, 'Application'), (KIND_READING, 'Lecture')]

    PLATFORM_CHOICES = [
        ('android', 'Android'),
        ('ios', 'iOS'),
        ('web', 'Navigateur'),
        ('other', 'Autre'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='activity_sessions'
    )
    kind = models.CharField(max_length=10, choices=KIND_CHOICES)
    # SET_NULL : supprimer un livre ne doit pas effacer le temps de lecture
    # des eleves, qui reste compte (livre « supprime ») dans les totaux.
    book = models.ForeignKey(
        'school.Book', on_delete=models.SET_NULL, null=True, blank=True, related_name='activity_sessions'
    )
    started_at = models.DateTimeField()
    ended_at = models.DateTimeField()
    active_seconds = models.PositiveIntegerField(default=0)
    pages_viewed = models.PositiveIntegerField(default=0)
    last_page = models.PositiveIntegerField(null=True, blank=True)
    # Avancement dans le livre, de 0 a 1 (EPUB : position ; PDF : page / total).
    progress = models.FloatField(null=True, blank=True)
    platform = models.CharField(max_length=10, choices=PLATFORM_CHOICES, default='other')
    client = models.CharField(max_length=40, blank=True, default='')
    # Heure serveur du dernier battement « en direct » : sert a compter les
    # eleves connectes. Reste vide pour une session envoyee apres coup.
    last_heartbeat_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Session d'activité"
        verbose_name_plural = "Sessions d'activité"
        indexes = [
            models.Index(fields=['kind', 'started_at']),
            models.Index(fields=['user', 'started_at']),
            models.Index(fields=['book', 'started_at']),
            models.Index(fields=['last_heartbeat_at']),
        ]

    def __str__(self):
        return f"{self.user_id} {self.kind} {self.started_at:%Y-%m-%d %H:%M} ({self.active_seconds}s)"
