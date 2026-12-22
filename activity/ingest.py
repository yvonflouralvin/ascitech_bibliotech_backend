"""Reception des sessions envoyees par les applications.

POST /api/apps/activity/
{
  "sessions": [
    {
      "id": "<uuid genere par le client>",
      "kind": "app" | "reading",
      "book": "<uuid>" | null,          # obligatoire pour `reading`
      "started_at": "2026-12-22T08:00:00Z",
      "ended_at": "2026-12-22T08:05:30Z",
      "active_seconds": 312,
      "pages_viewed": 7,                # facultatif
      "last_page": 12,                  # facultatif
      "progress": 0.34,                 # facultatif, 0..1
      "platform": "android" | "ios" | "web" | "other",
      "client": "flutter 1.2.0",        # facultatif
      "live": true                      # session en cours (battement), sinon envoi differe
    }
  ]
}

Reponse : {"accepted": n, "rejected": m}. Une session refusee (livre
inaccessible, dates incoherentes) n'empeche pas les autres d'etre enregistrees :
le client vide sa file dans tous les cas, sauf erreur reseau ou 5xx.

Les valeurs ne font que croitre : renvoyer une ancienne version d'une session
(file hors ligne rejouee) ne fait pas reculer les compteurs.
"""

import datetime
import uuid

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import status
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle
from rest_framework.views import APIView

from school.views import accessible_books

from .models import ActivitySession

MAX_SESSIONS_PER_REQUEST = 200
#: Au-dela, une session envoyee apres coup est jugee trop ancienne.
MAX_AGE = datetime.timedelta(days=60)
#: Tolerance sur l'horloge des appareils.
CLOCK_SKEW = datetime.timedelta(minutes=10)
MAX_SESSION_SECONDS = 24 * 3600
PLATFORMS = {choice for choice, _ in ActivitySession.PLATFORM_CHOICES}


class ActivityThrottle(UserRateThrottle):
    # Un battement toutes les 30 s par appareil, plus les envois de file.
    rate = '240/hour'


def _datetime(value):
    if not isinstance(value, str):
        return None
    parsed = parse_datetime(value)
    if parsed is None:
        return None
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed, datetime.timezone.utc)
    return parsed


def _int(value, maximum):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return max(0, min(number, maximum))


def clean_session(raw, now):
    """Session validee et bornee, ou None si elle doit etre ignoree."""
    if not isinstance(raw, dict):
        return None
    try:
        session_id = uuid.UUID(str(raw.get('id')))
    except ValueError:
        return None

    kind = raw.get('kind')
    if kind not in (ActivitySession.KIND_APP, ActivitySession.KIND_READING):
        return None

    started_at = _datetime(raw.get('started_at'))
    ended_at = _datetime(raw.get('ended_at')) or started_at
    if started_at is None or started_at > now + CLOCK_SKEW or started_at < now - MAX_AGE:
        return None
    ended_at = min(max(ended_at, started_at), now + CLOCK_SKEW)

    # Le temps actif ne peut pas depasser la duree de la session : protege
    # les statistiques contre un compteur client aberrant.
    span = int((ended_at - started_at).total_seconds()) + 60
    active = _int(raw.get('active_seconds'), min(span, MAX_SESSION_SECONDS)) or 0

    book_id = None
    if kind == ActivitySession.KIND_READING:
        try:
            book_id = uuid.UUID(str(raw.get('book')))
        except ValueError:
            return None

    progress = raw.get('progress')
    try:
        progress = None if progress is None else max(0.0, min(float(progress), 1.0))
    except (TypeError, ValueError):
        progress = None

    platform = raw.get('platform')
    return {
        'id': session_id,
        'kind': kind,
        'book_id': book_id,
        'started_at': started_at,
        'ended_at': ended_at,
        'active_seconds': active,
        'pages_viewed': _int(raw.get('pages_viewed'), 100000) or 0,
        'last_page': _int(raw.get('last_page'), 100000),
        'progress': progress,
        'platform': platform if platform in PLATFORMS else 'other',
        'client': str(raw.get('client') or '')[:40],
        'live': raw.get('live') is True,
    }


class ActivityIngestView(APIView):
    throttle_classes = [ActivityThrottle]

    def post(self, request):
        sessions = request.data.get('sessions') if isinstance(request.data, dict) else None
        if not isinstance(sessions, list):
            return Response({'detail': "Le champ 'sessions' est requis."}, status=status.HTTP_400_BAD_REQUEST)
        if len(sessions) > MAX_SESSIONS_PER_REQUEST:
            return Response(
                {'detail': f"{MAX_SESSIONS_PER_REQUEST} sessions au plus par envoi."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        now = timezone.now()
        cleaned = [clean_session(raw, now) for raw in sessions]
        valid = [s for s in cleaned if s is not None]

        # Meme regle d'acces que le catalogue : on ne mesure pas la lecture
        # d'un livre que l'utilisateur n'a pas le droit de consulter.
        wanted = {s['book_id'] for s in valid if s['book_id']}
        allowed = set(accessible_books(request.user).filter(id__in=wanted).values_list('id', flat=True))
        valid = [s for s in valid if s['book_id'] is None or s['book_id'] in allowed]

        accepted = 0
        with transaction.atomic():
            existing = {
                s.id: s
                for s in ActivitySession.objects.select_for_update().filter(id__in=[v['id'] for v in valid])
            }
            for data in valid:
                live = data.pop('live')
                current = existing.get(data['id'])
                if current is None:
                    ActivitySession.objects.create(
                        user=request.user, last_heartbeat_at=now if live else None, **data
                    )
                    accepted += 1
                    continue
                # Une session appartient a son createur : un identifiant
                # reutilise par un autre compte est ignore.
                if current.user_id != request.user.id or current.kind != data['kind']:
                    continue
                current.ended_at = max(current.ended_at, data['ended_at'])
                current.active_seconds = max(current.active_seconds, data['active_seconds'])
                current.pages_viewed = max(current.pages_viewed, data['pages_viewed'])
                if data['last_page'] is not None:
                    current.last_page = data['last_page']
                if data['progress'] is not None:
                    current.progress = data['progress']
                if live:
                    current.last_heartbeat_at = now
                current.save()
                accepted += 1

        return Response({'accepted': accepted, 'rejected': len(sessions) - accepted})
