"""Statistiques d'usage, calculees a partir des sessions d'activite.

Seuls les comptes eleves sont comptes : un administrateur qui verifie un livre
ne doit pas gonfler les chiffres de lecture.

Les regroupements par jour et par heure se font dans le fuseau des
etablissements (`STATS_TIME_ZONE`), pas en UTC.
"""

import datetime
from collections import defaultdict
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db.models import Count, Max, Min, Sum
from django.db.models.functions import ExtractHour, ExtractIsoWeekDay, TruncDate
from django.utils import timezone

from school.models import Book, Class, Student

from .models import ActivitySession

#: Un eleve est « en ligne » si son application a battu dans ce delai.
ONLINE_WINDOW = datetime.timedelta(seconds=90)
MAX_DAYS = 366


def stats_zone():
    return ZoneInfo(getattr(settings, 'STATS_TIME_ZONE', 'Africa/Kinshasa'))


def period_bounds(days):
    """Debut (minuit local, il y a `days - 1` jours) et fin (maintenant)."""
    days = max(1, min(int(days), MAX_DAYS))
    zone = stats_zone()
    now = timezone.now()
    today = now.astimezone(zone).date()
    first_day = today - datetime.timedelta(days=days - 1)
    start = datetime.datetime.combine(first_day, datetime.time.min, tzinfo=zone)
    return start, now, [first_day + datetime.timedelta(days=i) for i in range(days)]


def student_sessions(organization):
    return ActivitySession.objects.filter(user__student_profile__isnull=False, user__organization=organization)


def _students_by_user(user_ids):
    students = Student.objects.filter(user_id__in=user_ids).select_related('school_class', 'user')
    return {s.user_id: s for s in students}


def _student_ref(student):
    return {
        'id': student.id,
        'full_name': student.full_name,
        'class_name': student.school_class.name if student.school_class else None,
    }


def _daily(sessions, days):
    zone = stats_zone()
    rows = (
        sessions.annotate(day=TruncDate('started_at', tzinfo=zone))
        .values('day', 'kind')
        .annotate(seconds=Sum('active_seconds'), users=Count('user', distinct=True))
    )
    by_day = {day: {'date': day, 'reading_seconds': 0, 'app_seconds': 0, 'active_students': 0, 'readers': 0}
              for day in days}
    for row in rows:
        entry = by_day.get(row['day'])
        if entry is None:
            continue
        if row['kind'] == ActivitySession.KIND_READING:
            entry['reading_seconds'] = row['seconds'] or 0
            entry['readers'] = row['users']
        else:
            entry['app_seconds'] = row['seconds'] or 0
            entry['active_students'] = row['users']
    return [by_day[day] for day in days]


def _heatmap(sessions):
    """Secondes de lecture par jour de semaine (1 = lundi) et heure de debut."""
    zone = stats_zone()
    rows = (
        sessions.filter(kind=ActivitySession.KIND_READING)
        .annotate(
            weekday=ExtractIsoWeekDay('started_at', tzinfo=zone),
            hour=ExtractHour('started_at', tzinfo=zone),
        )
        .values('weekday', 'hour')
        .annotate(seconds=Sum('active_seconds'))
    )
    grid = [[0] * 24 for _ in range(7)]
    for row in rows:
        grid[row['weekday'] - 1][row['hour']] = row['seconds'] or 0
    return grid


def concurrency(organization, start, end, days):
    """Pic d'eleves connectes simultanement, par jour et sur la periode.

    Balayage des debuts et fins de sessions `app` : chaque eleve ne compte
    qu'une fois, meme connecte sur deux appareils.
    """
    zone = stats_zone()
    sessions = (
        student_sessions(organization)
        .filter(kind=ActivitySession.KIND_APP, started_at__lt=end, ended_at__gte=start)
        .values_list('user_id', 'started_at', 'ended_at')
    )
    events = []
    for user_id, began, ended in sessions:
        events.append((max(began, start), 1, user_id))
        events.append((max(ended, began), -1, user_id))
    # A heure egale, les fins passent avant les debuts : deux sessions qui se
    # touchent ne comptent pas comme simultanees.
    events.sort(key=lambda event: (event[0], event[1]))

    open_sessions = defaultdict(int)
    online = 0
    per_day = {day: 0 for day in days}
    peak = {'value': 0, 'at': None}
    for moment, delta, user_id in events:
        before = open_sessions[user_id]
        open_sessions[user_id] = before + delta
        if delta > 0 and before == 0:
            online += 1
        elif delta < 0 and before == 1:
            online -= 1
        if delta > 0:
            day = moment.astimezone(zone).date()
            if day in per_day and online > per_day[day]:
                per_day[day] = online
            if online > peak['value']:
                peak = {'value': online, 'at': moment}
    return per_day, peak


def live(organization):
    """Eleves actuellement connectes et livres en cours de lecture."""
    since = timezone.now() - ONLINE_WINDOW
    current = student_sessions(organization).filter(last_heartbeat_at__gte=since)

    online_users = set(current.filter(kind=ActivitySession.KIND_APP).values_list('user_id', flat=True))
    reading = list(
        current.filter(kind=ActivitySession.KIND_READING)
        .select_related('book')
        .order_by('started_at')
    )
    # Un eleve qui lit est en ligne, meme si son battement « app » a tarde.
    online_users |= {s.user_id for s in reading}
    students = _students_by_user(online_users)

    platforms = defaultdict(set)
    for user_id, platform in current.values_list('user_id', 'platform'):
        platforms[platform].add(user_id)

    seen = set()
    readers = []
    for session in reading:
        if session.user_id in seen or session.user_id not in students:
            continue
        seen.add(session.user_id)
        readers.append({
            'student': _student_ref(students[session.user_id]),
            'book': {'id': session.book_id, 'title': session.book.title if session.book else 'Livre supprimé'},
            'since': session.started_at,
            'active_seconds': session.active_seconds,
            'progress': session.progress,
        })

    return {
        'online': len(online_users),
        'reading': len(readers),
        'readers': readers,
        'by_platform': {platform: len(users) for platform, users in platforms.items()},
        'checked_at': timezone.now(),
    }


def _top_books(reading, limit=10, order='-seconds'):
    rows = list(
        reading.filter(book__isnull=False)
        .values('book_id', 'book__title', 'book__author')
        .annotate(seconds=Sum('active_seconds'), readers=Count('user', distinct=True), sessions=Count('id'))
        .order_by(order, 'book__title')[:limit]
    )
    # Avancement moyen : meilleure progression de chaque lecteur, moyennee.
    book_ids = [row['book_id'] for row in rows]
    best = (
        reading.filter(book_id__in=book_ids, progress__isnull=False)
        .values('book_id', 'user_id')
        .annotate(best=Max('progress'))
    )
    progress = defaultdict(list)
    for row in best:
        progress[row['book_id']].append(row['best'])
    return [
        {
            'id': row['book_id'],
            'title': row['book__title'],
            'author': row['book__author'],
            'seconds': row['seconds'] or 0,
            'readers': row['readers'],
            'sessions': row['sessions'],
            'avg_progress': (sum(progress[row['book_id']]) / len(progress[row['book_id']]))
            if progress[row['book_id']] else None,
        }
        for row in rows
    ]


def overview(organization, days=30):
    start, end, day_list = period_bounds(days)
    sessions = student_sessions(organization).filter(started_at__gte=start, started_at__lte=end)
    reading = sessions.filter(kind=ActivitySession.KIND_READING)
    app = sessions.filter(kind=ActivitySession.KIND_APP)

    totals_reading = reading.aggregate(seconds=Sum('active_seconds'), sessions=Count('id'),
                                       readers=Count('user', distinct=True), books=Count('book', distinct=True))
    totals_app = app.aggregate(seconds=Sum('active_seconds'), sessions=Count('id'),
                               students=Count('user', distinct=True))
    total_students = Student.objects.filter(user__organization=organization).count()
    active_students = totals_app['students'] or 0

    daily = _daily(sessions, day_list)
    per_day_peak, peak = concurrency(organization, start, end, day_list)
    for entry in daily:
        entry['peak_concurrent'] = per_day_peak.get(entry['date'], 0)

    # Eleves les plus assidus (temps de lecture), avec leur temps total dans l'app.
    top_reader_rows = list(
        reading.values('user_id')
        .annotate(seconds=Sum('active_seconds'), books=Count('book', distinct=True), sessions=Count('id'))
        .order_by('-seconds')[:10]
    )
    app_by_user = dict(
        app.filter(user_id__in=[r['user_id'] for r in top_reader_rows])
        .values('user_id').annotate(seconds=Sum('active_seconds')).values_list('user_id', 'seconds')
    )
    students = _students_by_user([r['user_id'] for r in top_reader_rows])
    top_students = [
        {
            'student': _student_ref(students[row['user_id']]),
            'reading_seconds': row['seconds'] or 0,
            'app_seconds': app_by_user.get(row['user_id'], 0) or 0,
            'books': row['books'],
            'sessions': row['sessions'],
        }
        for row in top_reader_rows
        if row['user_id'] in students
    ]

    # Par classe : effectif, eleves actifs, temps de lecture.
    class_reading = dict(
        reading.values('user__student_profile__school_class')
        .annotate(seconds=Sum('active_seconds')).values_list('user__student_profile__school_class', 'seconds')
    )
    class_active = dict(
        app.values('user__student_profile__school_class')
        .annotate(n=Count('user', distinct=True)).values_list('user__student_profile__school_class', 'n')
    )
    by_class = [
        {
            'id': item.id,
            'name': item.name,
            'students': item.n_students,
            'active_students': class_active.get(item.id, 0),
            'reading_seconds': class_reading.get(item.id, 0) or 0,
        }
        for item in Class.objects.filter(organization=organization).annotate(n_students=Count('students')).order_by('name')
    ]

    by_platform = [
        {'platform': row['platform'], 'students': row['students'], 'seconds': row['seconds'] or 0}
        for row in app.values('platform')
        .annotate(students=Count('user', distinct=True), seconds=Sum('active_seconds'))
        .order_by('-seconds')
    ]

    # Livres visibles par au moins une classe et que personne n'a ouverts.
    read_ids = reading.filter(book__isnull=False).values('book_id')
    unread = (
        Book.objects.filter(organization=organization, status=Book.STATUS_DONE, allowed_classes__isnull=False)
        .exclude(id__in=read_ids)
        .distinct()
    )

    reading_seconds = totals_reading['seconds'] or 0
    return {
        'period': {'days': len(day_list), 'start': start, 'end': end},
        'totals': {
            'reading_seconds': reading_seconds,
            'app_seconds': totals_app['seconds'] or 0,
            'reading_sessions': totals_reading['sessions'] or 0,
            'app_sessions': totals_app['sessions'] or 0,
            'readers': totals_reading['readers'] or 0,
            'books_read': totals_reading['books'] or 0,
            'active_students': active_students,
            'total_students': total_students,
            'inactive_students': max(total_students - active_students, 0),
            'avg_reading_per_reader': reading_seconds // totals_reading['readers'] if totals_reading['readers'] else 0,
            'avg_session_seconds': reading_seconds // totals_reading['sessions'] if totals_reading['sessions'] else 0,
            'peak_concurrent': peak['value'],
            'peak_concurrent_at': peak['at'],
        },
        'daily': daily,
        'heatmap': _heatmap(sessions),
        'top_books': _top_books(reading),
        'top_books_by_readers': _top_books(reading, order='-readers'),
        'top_students': top_students,
        'by_class': by_class,
        'by_platform': by_platform,
        'unread_books': {
            'count': unread.count(),
            'items': [{'id': b.id, 'title': b.title} for b in unread.order_by('title')[:10]],
        },
    }


def student_activity(student, days=30):
    start, end, day_list = period_bounds(days)
    all_sessions = ActivitySession.objects.filter(user_id=student.user_id)
    sessions = all_sessions.filter(started_at__gte=start, started_at__lte=end)
    reading = sessions.filter(kind=ActivitySession.KIND_READING)
    app = sessions.filter(kind=ActivitySession.KIND_APP)
    zone = stats_zone()

    books = [
        {
            'id': row['book_id'],
            'title': row['book__title'] or 'Livre supprimé',
            'seconds': row['seconds'] or 0,
            'sessions': row['sessions'],
            'progress': row['progress'],
            'first_read_at': row['first'],
            'last_read_at': row['last'],
            'pages': row['book__page'],
        }
        for row in reading.values('book_id', 'book__title', 'book__page')
        .annotate(seconds=Sum('active_seconds'), sessions=Count('id'), progress=Max('progress'),
                  first=Min('started_at'), last=Max('ended_at'))
        .order_by('-seconds')
    ]
    # Derniere page lue : celle de la session la plus recente de chaque livre.
    last_pages = {}
    for book_id, page in reading.filter(last_page__isnull=False).order_by('ended_at').values_list('book_id', 'last_page'):
        last_pages[book_id] = page
    for item in books:
        item['last_page'] = last_pages.get(item['id'])

    days_active = (
        app.annotate(day=TruncDate('started_at', tzinfo=zone)).values('day').distinct().count()
    )
    ever = all_sessions.aggregate(first=Min('started_at'), last=Max('ended_at'))
    recent = [
        {
            'id': s.id,
            'kind': s.kind,
            'book': {'id': s.book_id, 'title': s.book.title} if s.book else None,
            'started_at': s.started_at,
            'ended_at': s.ended_at,
            'active_seconds': s.active_seconds,
            'platform': s.platform,
            'progress': s.progress,
        }
        for s in sessions.select_related('book').order_by('-started_at')[:30]
    ]
    return {
        'period': {'days': len(day_list), 'start': start, 'end': end},
        'student': _student_ref(student),
        'online': all_sessions.filter(last_heartbeat_at__gte=timezone.now() - ONLINE_WINDOW).exists(),
        'totals': {
            'reading_seconds': reading.aggregate(s=Sum('active_seconds'))['s'] or 0,
            'app_seconds': app.aggregate(s=Sum('active_seconds'))['s'] or 0,
            'reading_sessions': reading.count(),
            'app_sessions': app.count(),
            'books': len(books),
            'days_active': days_active,
            'first_seen_at': ever['first'],
            'last_seen_at': ever['last'],
        },
        'books': books,
        'daily': _daily(sessions, day_list),
        'heatmap': _heatmap(sessions),
        'platforms': list(app.values('platform').annotate(seconds=Sum('active_seconds')).order_by('-seconds')),
        'recent': recent,
    }


def book_activity(book, days=30):
    start, end, day_list = period_bounds(days)
    reading = student_sessions(book.organization_id).filter(
        kind=ActivitySession.KIND_READING, book=book, started_at__gte=start, started_at__lte=end
    )
    rows = list(
        reading.values('user_id')
        .annotate(seconds=Sum('active_seconds'), sessions=Count('id'), progress=Max('progress'), last=Max('ended_at'))
        .order_by('-seconds')
    )
    students = _students_by_user([r['user_id'] for r in rows])
    readers = [
        {
            'student': _student_ref(students[row['user_id']]),
            'seconds': row['seconds'] or 0,
            'sessions': row['sessions'],
            'progress': row['progress'],
            'last_read_at': row['last'],
        }
        for row in rows
        if row['user_id'] in students
    ]
    seconds = sum(r['seconds'] for r in readers)
    progresses = [r['progress'] for r in readers if r['progress'] is not None]
    # Eleves qui y ont acces mais ne l'ont pas ouvert sur la periode.
    eligible = Student.objects.filter(school_class__in=book.allowed_classes.all()).count()
    return {
        'period': {'days': len(day_list), 'start': start, 'end': end},
        'totals': {
            'seconds': seconds,
            'readers': len(readers),
            'sessions': sum(r['sessions'] for r in readers),
            'eligible_students': eligible,
            'avg_progress': sum(progresses) / len(progresses) if progresses else None,
            'finished': sum(1 for p in progresses if p >= 0.95),
        },
        'readers': readers,
        'daily': [
            {'date': d['date'], 'reading_seconds': d['reading_seconds'], 'readers': d['readers']}
            for d in _daily(reading, day_list)
        ],
    }


def dashboard_summary(organization):
    """Chiffres d'usage du tableau de bord : en direct, aujourd'hui, 7 jours."""
    return {
        'live': live(organization),
        'today': overview_light(organization, 1),
        'week': overview_light(organization, 7),
    }


def overview_light(organization, days):
    start, end, _ = period_bounds(days)
    sessions = student_sessions(organization).filter(started_at__gte=start, started_at__lte=end)
    reading = sessions.filter(kind=ActivitySession.KIND_READING).aggregate(
        seconds=Sum('active_seconds'), readers=Count('user', distinct=True))
    app = sessions.filter(kind=ActivitySession.KIND_APP).aggregate(
        seconds=Sum('active_seconds'), students=Count('user', distinct=True))
    return {
        'reading_seconds': reading['seconds'] or 0,
        'readers': reading['readers'] or 0,
        'app_seconds': app['seconds'] or 0,
        'active_students': app['students'] or 0,
    }

