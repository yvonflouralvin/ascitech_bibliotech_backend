"""Tests de la mesure d'activite : reception des sessions et statistiques."""

import datetime
import uuid

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from school.models import Book, Class, Student

from . import stats
from .models import ActivitySession

User = get_user_model()

INGEST = '/api/apps/activity/'
ADMIN = '/api/apps/admin'


def iso(moment):
    return moment.isoformat().replace('+00:00', 'Z')


class ActivityTestCase(TestCase):
    def setUp(self):
        cache.clear()  # compteurs de limitation de debit
        self.class_a = Class.objects.create(name='1re A')
        self.class_b = Class.objects.create(name='2e B')
        self.book = Book.objects.create(title='Physique', publish_state='published', book_format='pdf',
                                        status=Book.STATUS_DONE, page=100)
        self.book.allowed_classes.add(self.class_a)
        self.other_book = Book.objects.create(title='Réservé', publish_state='published', book_format='pdf',
                                              status=Book.STATUS_DONE, page=10)
        self.other_book.allowed_classes.add(self.class_b)
        self.amani = self.make_student('amani', self.class_a)
        self.bola = self.make_student('bola', self.class_a)
        self.staff = User.objects.create_user(username='staff', email='staff@ecole.cd', password='x', is_staff=True)
        self.org = self.amani.user.organization
        self.client = APIClient()
        self.client.force_authenticate(self.amani.user)
        self.now = timezone.now()

    def make_student(self, name, school_class):
        user = User.objects.create_user(username=name, email=f'{name}@ecole.cd', password='motdepasse')
        return Student.objects.create(user=user, full_name=name.title(), school_class=school_class)

    def session(self, **overrides):
        payload = {
            'id': str(uuid.uuid4()),
            'kind': 'reading',
            'book': str(self.book.id),
            'started_at': iso(self.now - datetime.timedelta(minutes=10)),
            'ended_at': iso(self.now),
            'active_seconds': 540,
            'pages_viewed': 6,
            'last_page': 12,
            'progress': 0.12,
            'platform': 'android',
            'live': True,
        }
        payload.update(overrides)
        return payload

    def send(self, *sessions):
        return self.client.post(INGEST, {'sessions': list(sessions)}, format='json')

    def record(self, student, kind='reading', book=None, minutes_ago=60, seconds=600, **extra):
        started = self.now - datetime.timedelta(minutes=minutes_ago)
        return ActivitySession.objects.create(
            user=student.user, kind=kind, book=book if kind == 'reading' else None,
            started_at=started, ended_at=started + datetime.timedelta(seconds=seconds),
            active_seconds=seconds, **extra,
        )


class IngestTests(ActivityTestCase):
    def test_requires_authentication(self):
        self.client.force_authenticate(None)
        self.assertEqual(self.send(self.session()).status_code, 401)

    def test_records_a_live_reading_session(self):
        response = self.send(self.session())
        self.assertEqual(response.json(), {'accepted': 1, 'rejected': 0})
        session = ActivitySession.objects.get()
        self.assertEqual(session.user, self.amani.user)
        self.assertEqual(session.active_seconds, 540)
        self.assertIsNotNone(session.last_heartbeat_at)

    def test_resending_only_moves_counters_forward(self):
        payload = self.session(active_seconds=300, pages_viewed=5)
        self.send(payload)
        self.send({**payload, 'active_seconds': 120, 'pages_viewed': 2})  # ancienne version rejouee
        session = ActivitySession.objects.get()
        self.assertEqual(session.active_seconds, 300)
        self.assertEqual(session.pages_viewed, 5)
        self.send({**payload, 'active_seconds': 500, 'last_page': 40, 'progress': 0.4})
        session.refresh_from_db()
        self.assertEqual(session.active_seconds, 500)
        self.assertEqual(session.last_page, 40)

    def test_active_time_is_capped_by_the_session_span(self):
        self.send(self.session(active_seconds=999999))
        # 10 minutes de session + 60 s de tolerance
        self.assertEqual(ActivitySession.objects.get().active_seconds, 660)

    def test_inaccessible_book_is_rejected(self):
        response = self.send(self.session(book=str(self.other_book.id)), self.session(kind='app', book=None))
        self.assertEqual(response.json(), {'accepted': 1, 'rejected': 1})
        self.assertEqual(ActivitySession.objects.get().kind, 'app')

    def test_invalid_entries_are_skipped(self):
        response = self.send(
            self.session(id='pas-un-uuid'),
            self.session(kind='inconnu'),
            self.session(started_at=iso(self.now + datetime.timedelta(days=2))),
            self.session(started_at=iso(self.now - datetime.timedelta(days=90))),
            self.session(book=None),
            'texte',
        )
        self.assertEqual(response.json(), {'accepted': 0, 'rejected': 6})

    def test_offline_session_is_not_marked_live(self):
        self.send(self.session(live=False, started_at=iso(self.now - datetime.timedelta(days=3)),
                               ended_at=iso(self.now - datetime.timedelta(days=3, minutes=-20))))
        self.assertIsNone(ActivitySession.objects.get().last_heartbeat_at)

    def test_another_user_cannot_hijack_a_session(self):
        payload = self.session(active_seconds=100)
        self.send(payload)
        self.client.force_authenticate(self.bola.user)
        response = self.send({**payload, 'active_seconds': 500})
        self.assertEqual(response.json()['accepted'], 0)
        session = ActivitySession.objects.get()
        self.assertEqual(session.user, self.amani.user)
        self.assertEqual(session.active_seconds, 100)

    def test_payload_shape_is_checked(self):
        self.assertEqual(self.client.post(INGEST, {}, format='json').status_code, 400)
        too_many = [self.session() for _ in range(201)]
        self.assertEqual(self.send(*too_many).status_code, 400)


@override_settings(STATS_TIME_ZONE='Africa/Kinshasa')
class StatsTests(ActivityTestCase):
    def test_overview_totals_and_rankings(self):
        self.record(self.amani, 'app', minutes_ago=120, seconds=3600)
        self.record(self.amani, book=self.book, minutes_ago=110, seconds=1800, progress=0.5)
        self.record(self.bola, 'app', minutes_ago=90, seconds=1200)
        self.record(self.bola, book=self.book, minutes_ago=80, seconds=600, progress=0.1)
        # Le temps d'un administrateur n'est pas compte.
        ActivitySession.objects.create(user=self.staff, kind='app', started_at=self.now, ended_at=self.now,
                                       active_seconds=9999)

        data = stats.overview(self.org, 7)
        totals = data['totals']
        self.assertEqual(totals['reading_seconds'], 2400)
        self.assertEqual(totals['app_seconds'], 4800)
        self.assertEqual(totals['readers'], 2)
        self.assertEqual(totals['active_students'], 2)
        self.assertEqual(totals['avg_reading_per_reader'], 1200)
        self.assertEqual(data['top_books'][0]['title'], 'Physique')
        self.assertAlmostEqual(data['top_books'][0]['avg_progress'], 0.3)
        self.assertEqual(data['top_students'][0]['student']['full_name'], 'Amani')
        self.assertEqual(data['top_students'][0]['app_seconds'], 3600)
        self.assertEqual(len(data['daily']), 7)
        self.assertEqual(sum(d['reading_seconds'] for d in data['daily']), 2400)
        self.assertEqual(sum(sum(row) for row in data['heatmap']), 2400)
        self.assertEqual(data['by_class'][0]['active_students'], 2)
        self.assertEqual(data['unread_books']['count'], 1)  # « Réservé » n'a pas ete ouvert

    def test_peak_concurrency_counts_overlapping_students_once(self):
        # Amani : 2 appareils en meme temps ; Bola chevauche ensuite.
        self.record(self.amani, 'app', minutes_ago=60, seconds=1800)
        self.record(self.amani, 'app', minutes_ago=55, seconds=600)
        self.record(self.bola, 'app', minutes_ago=40, seconds=600)
        self.assertEqual(stats.overview(self.org, 1)['totals']['peak_concurrent'], 2)

    def test_back_to_back_sessions_are_not_simultaneous(self):
        first = self.record(self.amani, 'app', minutes_ago=60, seconds=600)
        ActivitySession.objects.create(user=self.bola.user, kind='app', started_at=first.ended_at,
                                       ended_at=first.ended_at + datetime.timedelta(minutes=5), active_seconds=300)
        self.assertEqual(stats.overview(self.org, 1)['totals']['peak_concurrent'], 1)

    def test_live_lists_current_readers(self):
        ActivitySession.objects.create(user=self.amani.user, kind='reading', book=self.book, started_at=self.now,
                                       ended_at=self.now, active_seconds=30, last_heartbeat_at=self.now)
        ActivitySession.objects.create(user=self.bola.user, kind='app', started_at=self.now, ended_at=self.now,
                                       active_seconds=30, platform='web',
                                       last_heartbeat_at=self.now - datetime.timedelta(minutes=5))
        data = stats.live(self.org)
        self.assertEqual(data['online'], 1)
        self.assertEqual(data['readers'][0]['book']['title'], 'Physique')

    def test_student_activity_per_book(self):
        self.record(self.amani, book=self.book, minutes_ago=200, seconds=900, last_page=10, progress=0.1)
        self.record(self.amani, book=self.book, minutes_ago=100, seconds=300, last_page=30, progress=0.3)
        self.record(self.amani, 'app', minutes_ago=200, seconds=2000)
        data = stats.student_activity(self.amani, 30)
        self.assertEqual(data['totals']['reading_seconds'], 1200)
        self.assertEqual(data['books'][0]['seconds'], 1200)
        self.assertEqual(data['books'][0]['last_page'], 30)
        self.assertEqual(data['books'][0]['progress'], 0.3)
        self.assertEqual(data['totals']['days_active'], 1)

    def test_deleted_book_keeps_reading_time(self):
        self.record(self.amani, book=self.book, seconds=500)
        self.book.delete()
        self.assertEqual(stats.overview(self.org, 7)['totals']['reading_seconds'], 500)
        self.assertEqual(stats.student_activity(self.amani)['books'][0]['title'], 'Livre supprimé')

    def test_late_evening_reading_counts_for_the_local_day(self):
        # 22 h 30 a Kinshasa (UTC+1) = 21 h 30 UTC : meme jour local.
        zone = stats.stats_zone()
        local_now = self.now.astimezone(zone)
        evening = local_now.replace(hour=22, minute=30, second=0, microsecond=0) - datetime.timedelta(days=1)
        ActivitySession.objects.create(user=self.amani.user, kind='reading', book=self.book,
                                       started_at=evening, ended_at=evening, active_seconds=60)
        data = stats.overview(self.org, 7)
        day = next(d for d in data['daily'] if d['reading_seconds'])
        self.assertEqual(day['date'], evening.date())
        self.assertEqual(data['heatmap'][evening.isoweekday() - 1][22], 60)


class AdminEndpointTests(ActivityTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.staff)
        self.record(self.amani, book=self.book, seconds=700)

    def test_endpoints(self):
        for url in ('activity/live/', 'activity/summary/', 'activity/overview/?days=7',
                    f'students/{self.amani.id}/activity/?days=7', f'books/{self.book.id}/activity/'):
            response = self.client.get(f'{ADMIN}/{url}')
            self.assertEqual(response.status_code, 200, url)
        book = self.client.get(f'{ADMIN}/books/{self.book.id}/activity/').json()
        self.assertEqual(book['totals']['readers'], 1)
        self.assertEqual(book['totals']['eligible_students'], 2)

    def test_students_cannot_read_stats(self):
        self.client.force_authenticate(self.amani.user)
        self.assertEqual(self.client.get(f'{ADMIN}/activity/overview/').status_code, 403)


class PurgeTests(ActivityTestCase):
    def test_purge_removes_only_old_sessions(self):
        from io import StringIO

        from django.core.management import call_command

        old = self.record(self.amani, 'app', minutes_ago=60 * 24 * 800)
        recent = self.record(self.amani, 'app')
        call_command('purge_activity', stdout=StringIO())
        self.assertFalse(ActivitySession.objects.filter(id=old.id).exists())
        self.assertTrue(ActivitySession.objects.filter(id=recent.id).exists())
