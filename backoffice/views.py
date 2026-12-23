"""Vues de l'administration : `/api/apps/admin/...`.

Reservees aux comptes `is_staff` ou superutilisateur (`IsAdminAccount`).
Contrairement au catalogue des eleves, elles exposent aussi les livres en
cours de traitement ou en erreur.
"""

import base64
import mimetypes
import shutil
import uuid

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Count, ProtectedError, Q
from django.http import HttpResponse
from django.utils import translation
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from activity import stats as activity_stats
from organizations.models import Organization
from school import content
from school.models import Book, Category, Class, Student

from . import student_import
from .permissions import IsAdminAccount, IsSuperuser
from .serializers import (
    BookListSerializer,
    BookSerializer,
    CategorySerializer,
    ClassSerializer,
    MeSerializer,
    OrganizationSerializer,
    StudentSerializer,
    UserSerializer,
)

User = get_user_model()


class AdminPagination(PageNumberPagination):
    page_size = 25
    page_size_query_param = 'page_size'
    max_page_size = 200


ORGANIZATION_HEADER = 'X-Organization'


def resolve_organization(request):
    """Organisation sur laquelle porte la requete.

    Un administrateur ne voit que la sienne. Un super-administrateur choisit
    avec l'en-tete `X-Organization` (identifiant), sa propre organisation
    par defaut.
    """
    user = request.user
    requested = request.headers.get(ORGANIZATION_HEADER, '').strip()
    if not user.is_superuser or not requested:
        return user.organization
    organization = Organization.objects.filter(pk=requested).first() if requested.isdigit() else None
    if organization is None:
        raise NotFound("Organisation introuvable.")
    return organization


class AdminViewMixin:
    """Permission commune, organisation courante et messages en francais.

    Toutes les requetes de l'administration sont limitees a `self.organization`.

    Le projet est en `en-us` : changer `LANGUAGE_CODE` modifierait aussi les
    messages de l'API des eleves. La langue n'est donc activee que le temps
    d'une requete de l'administration.
    """

    permission_classes = [IsAdminAccount]

    def initial(self, request, *args, **kwargs):
        translation.activate('fr')
        super().initial(request, *args, **kwargs)
        # Apres l'authentification et le controle des droits.
        self.organization = resolve_organization(request)

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['organization'] = getattr(self, 'organization', None)
        return context

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        translation.deactivate()
        return response


def _flag(request, name):
    value = request.query_params.get(name)
    if value is None or value == '':
        return None
    return value.lower() in ('1', 'true', 'oui', 'yes')


# --- Session -----------------------------------------------------------------


class MeView(AdminViewMixin, APIView):
    """GET /admin/me/ — compte connecte. 403 si ce n'est pas un administrateur."""

    def get(self, request):
        organization = self.organization
        return Response({
            **MeSerializer(request.user).data,
            'current_organization': {'id': organization.id, 'name': organization.name, 'slug': organization.slug},
        })


# --- Tableau de bord ---------------------------------------------------------


def _days(request, default=30):
    try:
        return max(1, min(int(request.query_params.get('days', default)), activity_stats.MAX_DAYS))
    except ValueError:
        return default


class ActivityLiveView(AdminViewMixin, APIView):
    """GET /admin/activity/live/ — eleves connectes et lectures en cours."""

    def get(self, request):
        return Response(activity_stats.live(self.organization))


class ActivitySummaryView(AdminViewMixin, APIView):
    """GET /admin/activity/summary/ — en direct, aujourd'hui, 7 jours."""

    def get(self, request):
        return Response(activity_stats.dashboard_summary(self.organization))


class ActivityOverviewView(AdminViewMixin, APIView):
    """GET /admin/activity/overview/?days=30 — statistiques detaillees."""

    def get(self, request):
        return Response(activity_stats.overview(self.organization, _days(request)))


class StatsView(AdminViewMixin, APIView):
    def get(self, request):
        organization = self.organization
        books = Book.objects.filter(organization=organization)
        by_status = {row['status']: row['n'] for row in books.values('status').annotate(n=Count('id'))}

        errors = books.filter(status=Book.STATUS_ERROR).order_by('-updated_at')[:10]
        recent = books.order_by('-created_at')[:6]

        classes = Class.objects.filter(organization=organization).annotate(
            student_count=Count('students', distinct=True),
            book_count=Count('accessible_books', distinct=True),
        ).order_by('name')

        categories = (
            Category.objects.filter(organization=organization)
            .annotate(book_count=Count('books')).order_by('order', 'name')
        )
        students = Student.objects.filter(user__organization=organization)

        return Response({
            'books': {
                'total': books.count(),
                'by_status': {key: by_status.get(key, 0) for key, _ in Book.STATUS_CHOICES},
                'uncategorized': books.filter(categories__isnull=True).count(),
                # Invisibles pour les eleves : aucune classe autorisee.
                'without_classes': books.filter(allowed_classes__isnull=True).count(),
            },
            'students': {
                'total': students.count(),
                'without_class': students.filter(school_class__isnull=True).count(),
            },
            'admins': User.objects.filter(organization=organization).filter(Q(is_staff=True) | Q(is_superuser=True)).count(),
            'errors': [
                {'id': b.id, 'title': b.title, 'updated_at': b.updated_at} for b in errors
            ],
            'recent': [
                {'id': b.id, 'title': b.title, 'status': b.status, 'created_at': b.created_at}
                for b in recent
            ],
            'classes': [
                {'id': c.id, 'name': c.name, 'student_count': c.student_count, 'book_count': c.book_count}
                for c in classes
            ],
            'categories': [
                {'id': c.id, 'name': c.name, 'book_count': c.book_count} for c in categories
            ],
        })


# --- Livres ------------------------------------------------------------------


#: Relations multiples d'un livre, envoyees en multipart par le client.
BOOK_M2M_FIELDS = ('allowed_classes', 'categories')


def _book_payload(request):
    """Donnees du formulaire livre, quel que soit l'encodage.

    En multipart, DRF ne sait pas vider une relation multiple : une liste vide
    n'est simplement pas transmise. Le client envoie donc une valeur vide
    (`categories=`), retiree ici, pour signifier « aucune ».
    """
    data = request.data
    if not hasattr(data, 'getlist'):
        return data
    payload = {}
    for key in data.keys():
        if key in BOOK_M2M_FIELDS:
            payload[key] = [value for value in data.getlist(key) if value != '']
        else:
            payload[key] = data.get(key)
    return payload


class BookViewSet(AdminViewMixin, viewsets.ModelViewSet):
    pagination_class = AdminPagination
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    lookup_field = 'id'

    ORDERINGS = {
        'title': 'title',
        '-title': '-title',
        'created': 'created_at',
        '-created': '-created_at',
        'updated': 'updated_at',
        '-updated': '-updated_at',
    }

    def get_serializer_class(self):
        return BookListSerializer if self.action == 'list' else BookSerializer

    def get_queryset(self):
        books = Book.objects.filter(organization=self.organization).prefetch_related('categories', 'allowed_classes')
        if self.action != 'list':
            return books

        params = self.request.query_params
        search = params.get('search', '').strip()
        if search:
            books = books.filter(
                Q(title__icontains=search) | Q(author__icontains=search) | Q(description__icontains=search)
            )
        for field in ('status', 'book_format', 'publish_state'):
            value = params.get(field)
            if value:
                books = books.filter(**{field: value})

        category = params.get('category')
        if category == 'none':
            books = books.filter(categories__isnull=True)
        elif category:
            books = books.filter(categories__id=category)

        school_class = params.get('class')
        if school_class == 'none':
            books = books.filter(allowed_classes__isnull=True)
        elif school_class:
            books = books.filter(allowed_classes__id=school_class)

        ordering = self.ORDERINGS.get(params.get('ordering', ''), '-created_at')
        return books.order_by(ordering, 'title').distinct()

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=_book_payload(request))
        serializer.is_valid(raise_exception=True)
        book = serializer.save(organization=self.organization)
        return Response(BookSerializer(book, context=self.get_serializer_context()).data,
                        status=status.HTTP_201_CREATED)

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop('partial', False)
        book = self.get_object()
        serializer = self.get_serializer(book, data=_book_payload(request), partial=partial)
        serializer.is_valid(raise_exception=True)
        book = serializer.save()
        return Response(BookSerializer(book, context=self.get_serializer_context()).data)

    def perform_destroy(self, book):
        """Supprime aussi le fichier source et les pages converties.

        Le fichier source est servi publiquement (`/books/<id>.<ext>`) : un
        livre retire, par exemple faute de droits, ne doit plus y etre lisible.
        """
        book_file = book.book_file
        book_id = book.id
        book.delete()
        if book_file:
            Book._delete_file(book_file)
        directory = content.book_directory(book_id)
        if directory is not None and directory.is_dir():
            shutil.rmtree(directory, ignore_errors=True)

    @action(detail=True, methods=['post'])
    def retry(self, request, id=None):
        """Remet le livre dans la file du processeur."""
        book = self.get_object()
        if book.status == Book.STATUS_PROCESSING:
            return Response(
                {'detail': "Le livre est en cours de traitement."},
                status=status.HTTP_409_CONFLICT,
            )
        book.status = Book.STATUS_PENDING
        book.processing_error = None
        book.save(update_fields=['status', 'processing_error', 'updated_at'])
        return Response(BookSerializer(book, context=self.get_serializer_context()).data)

    @action(detail=True, methods=['get'])
    def cover(self, request, id=None):
        """Vignette de couverture (octets de l'image), 404 sans couverture.

        Distincte de `/books/<id>/cover/` des eleves : elle couvre aussi les
        livres non encore traites et renvoie directement l'image, plus simple a
        afficher dans une balise <img>.
        """
        book = self.get_object()
        path = content.cover_image_path(book) or content.resolve_cover(book.id, book.cover_page)
        if path is None:
            return Response({'detail': "Pas de couverture."}, status=status.HTTP_404_NOT_FOUND)

        try:
            width = int(request.query_params.get('width', 240))
        except ValueError:
            width = 240

        thumbnail = content.build_thumbnail(path, width)
        try:
            if thumbnail is not None:
                payload, mime = thumbnail
                data = base64.b64decode(payload)
            elif path.suffix.lower() in content.BINARY_SUFFIXES:
                data = path.read_bytes()
                mime = mimetypes.guess_type(path.name)[0] or content.DEFAULT_MIME
            else:
                text = content.read_page_payload(path)
                data, mime = base64.b64decode(text), content.guess_mime(text)
        except (OSError, ValueError):
            return Response({'detail': "Couverture illisible."}, status=status.HTTP_404_NOT_FOUND)

        response = HttpResponse(data, content_type=mime)
        response['Cache-Control'] = 'private, max-age=300'
        return response

    @action(detail=True, methods=['get'])
    def activity(self, request, id=None):
        """Lecteurs du livre et temps passe, sur `days` jours."""
        return Response(activity_stats.book_activity(self.get_object(), _days(request)))

    @action(detail=False, methods=['post'], parser_classes=[JSONParser])
    def bulk(self, request):
        """Action groupee : `{"action": "clear_categories" | "delete", "ids": [...]}`."""
        ids = request.data.get('ids') or []
        operation = request.data.get('action')
        if not isinstance(ids, list) or not ids:
            return Response({'detail': "Aucun livre sélectionné."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            ids = [uuid.UUID(str(value)) for value in ids]
        except ValueError:
            return Response({'detail': "Identifiants invalides."}, status=status.HTTP_400_BAD_REQUEST)
        books = list(Book.objects.filter(organization=self.organization, id__in=ids))

        if operation == 'clear_categories':
            for book in books:
                book.categories.clear()
        elif operation == 'delete':
            for book in books:
                self.perform_destroy(book)
        else:
            return Response({'detail': "Action inconnue."}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'count': len(books)})


# --- Classes et categories --------------------------------------------------


class ClassViewSet(AdminViewMixin, viewsets.ModelViewSet):
    serializer_class = ClassSerializer
    pagination_class = None

    def get_queryset(self):
        return Class.objects.filter(organization=self.organization).annotate(
            student_count=Count('students', distinct=True),
            book_count=Count('accessible_books', distinct=True),
        ).order_by('name')

    def perform_create(self, serializer):
        serializer.save(organization=self.organization)


class CategoryViewSet(AdminViewMixin, viewsets.ModelViewSet):
    serializer_class = CategorySerializer
    pagination_class = None

    def get_queryset(self):
        return (
            Category.objects.filter(organization=self.organization)
            .annotate(book_count=Count('books')).order_by('order', 'name')
        )

    def perform_create(self, serializer):
        serializer.save(organization=self.organization)


# --- Eleves ------------------------------------------------------------------


class StudentViewSet(AdminViewMixin, viewsets.ModelViewSet):
    serializer_class = StudentSerializer
    pagination_class = AdminPagination

    def get_queryset(self):
        students = Student.objects.filter(user__organization=self.organization).select_related('user', 'school_class')
        if self.action != 'list':
            return students
        params = self.request.query_params
        search = params.get('search', '').strip()
        if search:
            students = students.filter(
                Q(full_name__icontains=search)
                | Q(user__email__icontains=search)
                | Q(user__username__icontains=search)
            )
        school_class = params.get('class')
        if school_class == 'none':
            students = students.filter(school_class__isnull=True)
        elif school_class:
            students = students.filter(school_class_id=school_class)
        return students.order_by('full_name')

    def perform_destroy(self, student):
        """Supprimer un eleve supprime aussi son compte de connexion.

        Un administrateur qui aurait un profil eleve garde son compte.
        """
        user = student.user
        if user.is_staff or user.is_superuser:
            student.delete()
        else:
            user.delete()

    @action(detail=True, methods=['get'], url_path='activity')
    def activity(self, request, pk=None):
        """Temps passe par l'eleve dans l'application et sur chaque livre."""
        return Response(activity_stats.student_activity(self.get_object(), _days(request)))

    @action(detail=False, methods=['post'], url_path='import', parser_classes=[MultiPartParser])
    def import_csv(self, request):
        upload = request.FILES.get('file')
        if upload is None:
            return Response({'detail': "Aucun fichier reçu."}, status=status.HTTP_400_BAD_REQUEST)
        dry_run = str(request.data.get('dry_run', 'true')).lower() in ('1', 'true', 'oui', 'yes')

        try:
            rows = student_import.parse(upload.read(student_import.MAX_BYTES + 1), self.organization)
        except student_import.StudentImportError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        error_count = sum(1 for row in rows if row['errors'])
        created = 0
        if not dry_run and not error_count:
            student_import.create_students(rows, self.organization)
            created = len(rows)

        report_rows = []
        for row in rows:
            item = {key: value for key, value in row.items() if key != 'password'}
            # Les mots de passe ne sont renvoyes qu'une fois les comptes crees,
            # pour la fiche a distribuer aux eleves.
            if created:
                item['password'] = row['password']
            report_rows.append(item)

        return Response(
            {'dry_run': dry_run, 'created': created, 'error_count': error_count, 'rows': report_rows},
            status=status.HTTP_400_BAD_REQUEST if (error_count and not dry_run) else status.HTTP_200_OK,
        )


# --- Comptes -----------------------------------------------------------------


class UserViewSet(AdminViewMixin, viewsets.ModelViewSet):
    serializer_class = UserSerializer
    pagination_class = AdminPagination

    def get_queryset(self):
        users = User.objects.filter(organization=self.organization).select_related('student_profile')
        if self.action != 'list':
            return users
        params = self.request.query_params
        search = params.get('search', '').strip()
        if search:
            users = users.filter(
                Q(email__icontains=search) | Q(full_name__icontains=search) | Q(username__icontains=search)
            )
        role = params.get('role')
        if role == 'admin':
            users = users.filter(Q(is_staff=True) | Q(is_superuser=True))
        elif role == 'student':
            users = users.filter(student_profile__isnull=False)
        elif role == 'other':
            users = users.filter(is_staff=False, is_superuser=False, student_profile__isnull=True)
        active = _flag(self.request, 'active')
        if active is not None:
            users = users.filter(is_active=active)
        return users.order_by('email')

    def perform_destroy(self, user):
        actor = self.request.user
        if user.pk == actor.pk:
            raise ValidationError({'detail': "Vous ne pouvez pas supprimer votre propre compte."})
        if (user.is_staff or user.is_superuser) and not actor.is_superuser:
            raise PermissionDenied("Seul un super-administrateur peut supprimer un compte administrateur.")
        user.delete()


# --- Organisations (super-administrateurs) ----------------------------------


class OrganizationViewSet(AdminViewMixin, viewsets.ModelViewSet):
    """Etablissements de la plateforme. Reserve aux super-administrateurs."""

    permission_classes = [IsSuperuser]
    serializer_class = OrganizationSerializer
    pagination_class = None

    def get_queryset(self):
        return Organization.objects.annotate(
            user_count=Count('users', distinct=True),
            student_count=Count('users__student_profile', distinct=True),
            book_count=Count('books', distinct=True),
            class_count=Count('classes', distinct=True),
        ).order_by('name')

    def perform_update(self, serializer):
        if serializer.instance.pk == self.request.user.organization_id and serializer.validated_data.get('is_active') is False:
            raise ValidationError({'is_active': "Vous ne pouvez pas désactiver votre propre organisation."})
        serializer.save()

    def perform_destroy(self, organization):
        if organization.pk == self.request.user.organization_id:
            raise ValidationError({'detail': "Vous ne pouvez pas supprimer votre propre organisation."})
        try:
            # Les domaines vides partent avec l'organisation ; livres, classes
            # et comptes la protegent (on_delete=PROTECT).
            with transaction.atomic():
                organization.categories.filter(books__isnull=True).delete()
                organization.delete()
        except ProtectedError:
            raise ValidationError({
                'detail': "Cette organisation contient encore des livres, des classes ou des comptes. "
                          "Désactivez-la plutôt.",
            })
