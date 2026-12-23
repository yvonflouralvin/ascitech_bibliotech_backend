"""Organisations : connexion, cloisonnement des donnees, gestion par les super-admins."""

import datetime
import io
import shutil
import tempfile
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from activity import stats
from activity.models import ActivitySession
from school.models import Book, Category, Class, Student

from .models import DEFAULT_ORGANIZATION_SLUG, Organization

User = get_user_model()

LOGIN = '/api/apps/auth/'
ADMIN = '/api/apps/admin'


class OrganizationTestCase(TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        overrides = override_settings(
            MEDIA_ROOT=self.tmp / 'media',
            BOOKS_CONTENT_ROOT=self.tmp / 'content',
            BOOKS_COVER_ROOT=self.tmp / 'covers',
            BOOKS_THUMBNAIL_ROOT=self.tmp / 'thumbs',
        )
        overrides.enable()
        self.addCleanup(overrides.disable)

        self.ascitech = Organization.objects.get(slug=DEFAULT_ORGANIZATION_SLUG)
        self.other = Organization.objects.create(name='Lycée Wima', slug='wima')

        self.class_a = Class.objects.create(organization=self.ascitech, name='6e A')
        self.class_b = Class.objects.create(organization=self.other, name='6e A')  # meme nom, autre etablissement
        self.book_a = Book.objects.create(organization=self.ascitech, title='Physique', book_format='pdf',
                                          status=Book.STATUS_DONE, page=3)
        self.book_a.allowed_classes.add(self.class_a)
        self.book_b = Book.objects.create(organization=self.other, title='Chimie', book_format='pdf',
                                          status=Book.STATUS_DONE, page=3)
        self.book_b.allowed_classes.add(self.class_b)

        self.staff_a = self.make_user(self.ascitech, 'admin@ecole.cd', is_staff=True)
        self.staff_b = self.make_user(self.other, 'admin@ecole.cd', is_staff=True)  # meme email
        self.root = self.make_user(self.ascitech, 'root@ecole.cd', is_staff=True, is_superuser=True)
        self.client = APIClient()

    def make_user(self, organization, email, password='motdepasse', **extra):
        return User.objects.create_user(organization=organization, email=email,
                                        username=email.split('@')[0], password=password, **extra)

    def make_student(self, organization, email, school_class, password='motdepasse'):
        user = self.make_user(organization, email, password)
        return Student.objects.create(user=user, full_name=email.split('@')[0].title(), school_class=school_class)

    def login(self, **payload):
        return self.client.post(LOGIN, payload, format='json')


class MigrationDefaultsTests(OrganizationTestCase):
    def test_default_organization_exists(self):
        self.assertEqual(self.ascitech.name, 'Ascitech')

    def test_objects_without_organization_join_the_default_one(self):
        self.assertEqual(Class.objects.create(name='Sans org').organization, self.ascitech)
        self.assertEqual(User.objects.create_user(email='x@y.cd', username='x', password='p').organization,
                         self.ascitech)


class LoginTests(OrganizationTestCase):
    def test_unique_email_logs_in_without_code(self):
        self.make_student(self.ascitech, 'amani@ecole.cd', self.class_a)
        response = self.login(email='amani@ecole.cd', password='motdepasse')
        self.assertEqual(response.status_code, 200)
        self.assertIn('access', response.json())

    def test_email_is_case_insensitive(self):
        self.make_student(self.ascitech, 'amani@ecole.cd', self.class_a)
        self.assertEqual(self.login(email='Amani@Ecole.cd', password='motdepasse').status_code, 200)

    def test_same_email_different_passwords_needs_no_code(self):
        self.make_student(self.ascitech, 'amani@gmail.com', self.class_a, password='premier1')
        b = self.make_student(self.other, 'amani@gmail.com', self.class_b, password='second22')
        response = self.login(email='amani@gmail.com', password='second22')
        self.assertEqual(response.status_code, 200)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.json()['access']}")
        titles = [item['title'] for item in self.client.get('/api/apps/books/').json()]
        self.assertEqual(titles, ['Chimie'])
        self.assertEqual(b.user.organization, self.other)

    def test_ambiguous_login_requires_the_organization_code(self):
        self.make_student(self.ascitech, 'amani@gmail.com', self.class_a)
        self.make_student(self.other, 'amani@gmail.com', self.class_b)
        response = self.login(email='amani@gmail.com', password='motdepasse')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['code'], 'organization_required')
        self.assertEqual(self.login(email='amani@gmail.com', password='motdepasse',
                                    organization='WIMA').status_code, 200)

    def test_wrong_password_or_code_is_a_plain_401(self):
        self.make_student(self.ascitech, 'amani@ecole.cd', self.class_a)
        self.assertEqual(self.login(email='amani@ecole.cd', password='mauvais').status_code, 401)
        self.assertEqual(self.login(email='inconnu@ecole.cd', password='motdepasse').status_code, 401)
        self.assertEqual(self.login(email='amani@ecole.cd', password='motdepasse',
                                    organization='wima').status_code, 401)

    def test_inactive_organization_cannot_log_in_nor_use_tokens(self):
        self.make_student(self.other, 'eleve@wima.cd', self.class_b)
        access = self.login(email='eleve@wima.cd', password='motdepasse').json()['access']
        self.other.is_active = False
        self.other.save()
        self.assertEqual(self.login(email='eleve@wima.cd', password='motdepasse').status_code, 401)
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {access}')
        self.assertEqual(self.client.get('/api/apps/books/').status_code, 401)


class CatalogueIsolationTests(OrganizationTestCase):
    def test_staff_catalogue_is_limited_to_its_organization(self):
        self.client.force_authenticate(self.staff_b)
        titles = [item['title'] for item in self.client.get('/api/apps/books/').json()]
        self.assertEqual(titles, ['Chimie'])
        self.assertEqual(self.client.get(f'/api/apps/books/{self.book_a.id}/').status_code, 404)

    def test_activity_for_another_organization_book_is_rejected(self):
        student = self.make_student(self.other, 'eleve@wima.cd', self.class_b)
        self.client.force_authenticate(student.user)
        now = timezone.now()
        response = self.client.post('/api/apps/activity/', {'sessions': [{
            'id': '6f1c2a5e-8d0b-4c1e-9b7a-2f3e4d5c6b7a', 'kind': 'reading', 'book': str(self.book_a.id),
            'started_at': (now - datetime.timedelta(minutes=5)).isoformat(), 'ended_at': now.isoformat(),
            'active_seconds': 200, 'platform': 'web',
        }]}, format='json')
        self.assertEqual(response.json(), {'accepted': 0, 'rejected': 1})


class AdminIsolationTests(OrganizationTestCase):
    def test_lists_only_show_the_admin_organization(self):
        self.client.force_authenticate(self.staff_b)
        books = self.client.get(f'{ADMIN}/books/').json()['results']
        self.assertEqual([b['title'] for b in books], ['Chimie'])
        self.assertEqual([c['id'] for c in self.client.get(f'{ADMIN}/classes/').json()], [self.class_b.id])
        emails = {u['email'] for u in self.client.get(f'{ADMIN}/users/').json()['results']}
        self.assertEqual(emails, {'admin@ecole.cd'})
        self.assertEqual(self.client.get(f'{ADMIN}/stats/').json()['books']['total'], 1)

    def test_other_organization_objects_are_not_found(self):
        self.client.force_authenticate(self.staff_b)
        self.assertEqual(self.client.get(f'{ADMIN}/books/{self.book_a.id}/').status_code, 404)
        self.assertEqual(self.client.delete(f'{ADMIN}/classes/{self.class_a.id}/').status_code, 404)
        response = self.client.post(f'{ADMIN}/books/bulk/', {'action': 'delete', 'ids': [str(self.book_a.id)]},
                                    format='json')
        self.assertEqual(response.json()['count'], 0)
        self.assertTrue(Book.objects.filter(id=self.book_a.id).exists())

    def test_cannot_attach_another_organization_class(self):
        self.client.force_authenticate(self.staff_b)
        response = self.client.post(f'{ADMIN}/books/', {
            'title': 'Nouveau', 'book_format': 'pdf', 'publish_state': 'draft',
            'book_file': SimpleUploadedFile('n.pdf', b'%PDF-1.4\n%%EOF\n', content_type='application/pdf'),
            'allowed_classes': [self.class_a.id],
        }, format='multipart')
        self.assertEqual(response.status_code, 400)
        self.assertIn('allowed_classes', response.json())

    def test_created_objects_belong_to_the_admin_organization(self):
        self.client.force_authenticate(self.staff_b)
        response = self.client.post(f'{ADMIN}/classes/', {'name': '1re B'}, format='json')
        self.assertEqual(Class.objects.get(id=response.json()['id']).organization, self.other)
        # Meme nom qu'une classe d'Ascitech : autorise ici, refuse en double.
        self.assertEqual(self.client.post(f'{ADMIN}/categories/', {'name': 'Sciences'}, format='json').status_code, 201)
        self.assertEqual(self.client.post(f'{ADMIN}/classes/', {'name': '6e a'}, format='json').status_code, 400)

    def test_same_student_email_allowed_in_two_organizations(self):
        self.make_student(self.ascitech, 'amani@gmail.com', self.class_a)
        self.client.force_authenticate(self.staff_b)
        payload = {'full_name': 'Amani', 'email': 'amani@gmail.com', 'username': 'amani',
                   'password': 'motdepasse', 'school_class': self.class_b.id}
        response = self.client.post(f'{ADMIN}/students/', payload, format='json')
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(Student.objects.get(id=response.json()['id']).user.organization, self.other)
        self.assertEqual(self.client.post(f'{ADMIN}/students/', payload, format='json').status_code, 400)
        # Classe d'une autre organisation : refusee.
        payload.update(email='autre@gmail.com', username='autre', school_class=self.class_a.id)
        self.assertEqual(self.client.post(f'{ADMIN}/students/', payload, format='json').status_code, 400)

    def test_csv_import_is_scoped(self):
        self.make_student(self.ascitech, 'amani@gmail.com', self.class_a)
        self.client.force_authenticate(self.staff_b)
        csv = 'nom;email;classe\nAmani;amani@gmail.com;6e A\n'.encode()
        response = self.client.post(f'{ADMIN}/students/import/', {
            'file': SimpleUploadedFile('eleves.csv', csv, content_type='text/csv'), 'dry_run': 'false',
        }, format='multipart')
        self.assertEqual(response.status_code, 200, response.content)
        student = Student.objects.get(user__organization=self.other)
        self.assertEqual(student.school_class, self.class_b)

    def test_stats_are_scoped(self):
        student_a = self.make_student(self.ascitech, 'a@ecole.cd', self.class_a)
        now = timezone.now()
        ActivitySession.objects.create(user=student_a.user, kind='reading', book=self.book_a,
                                       started_at=now, ended_at=now, active_seconds=600)
        self.assertEqual(stats.overview(self.ascitech, 7)['totals']['reading_seconds'], 600)
        self.assertEqual(stats.overview(self.other, 7)['totals']['reading_seconds'], 0)

    def test_header_is_ignored_for_non_superusers(self):
        self.client.force_authenticate(self.staff_b)
        books = self.client.get(f'{ADMIN}/books/', HTTP_X_ORGANIZATION=str(self.ascitech.id)).json()['results']
        self.assertEqual([b['title'] for b in books], ['Chimie'])

    def test_superuser_switches_organization(self):
        self.client.force_authenticate(self.root)
        own = self.client.get(f'{ADMIN}/books/').json()['results']
        self.assertEqual([b['title'] for b in own], ['Physique'])
        other = self.client.get(f'{ADMIN}/books/', HTTP_X_ORGANIZATION=str(self.other.id)).json()['results']
        self.assertEqual([b['title'] for b in other], ['Chimie'])
        me = self.client.get(f'{ADMIN}/me/', HTTP_X_ORGANIZATION=str(self.other.id)).json()
        self.assertEqual(me['current_organization']['slug'], 'wima')
        self.assertEqual(me['organization']['slug'], DEFAULT_ORGANIZATION_SLUG)
        self.assertEqual(self.client.get(f'{ADMIN}/books/', HTTP_X_ORGANIZATION='9999').status_code, 404)


class OrganizationAdminTests(OrganizationTestCase):
    def test_only_superusers_manage_organizations(self):
        self.client.force_authenticate(self.staff_a)
        self.assertEqual(self.client.get(f'{ADMIN}/organizations/').status_code, 403)

    def test_create_with_domains_and_first_admin(self):
        self.client.force_authenticate(self.root)
        response = self.client.post(f'{ADMIN}/organizations/', {
            'name': 'Collège Boboto', 'admin_email': 'direction@boboto.cd', 'admin_password': 'motdepasse',
            'admin_full_name': 'Directeur',
        }, format='json')
        self.assertEqual(response.status_code, 201, response.content)
        organization = Organization.objects.get(id=response.json()['id'])
        self.assertEqual(organization.slug, 'college-boboto')
        self.assertEqual(Category.objects.filter(organization=organization).count(), 9)
        # Memes codes de domaine que chez Ascitech : le classement automatique s'applique.
        self.assertTrue(Category.objects.filter(organization=organization, slug='arts-et-culture').exists())
        admin = User.objects.get(organization=organization)
        self.assertTrue(admin.is_staff and not admin.is_superuser)
        self.assertEqual(self.login(email='direction@boboto.cd', password='motdepasse').status_code, 200)

    def test_duplicate_code_is_refused(self):
        self.client.force_authenticate(self.root)
        response = self.client.post(f'{ADMIN}/organizations/', {'name': 'Autre', 'slug': 'Wima'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('slug', response.json())

    def test_non_empty_organization_cannot_be_deleted(self):
        self.client.force_authenticate(self.root)
        self.assertEqual(self.client.delete(f'{ADMIN}/organizations/{self.other.id}/').status_code, 400)
        self.assertTrue(Organization.objects.filter(id=self.other.id).exists())
        empty = Organization.objects.create(name='Vide', slug='vide')
        Category.objects.create(organization=empty, name='Arts')
        self.assertEqual(self.client.delete(f'{ADMIN}/organizations/{empty.id}/').status_code, 204)

    def test_superuser_cannot_deactivate_own_organization(self):
        self.client.force_authenticate(self.root)
        response = self.client.patch(f'{ADMIN}/organizations/{self.ascitech.id}/', {'is_active': False}, format='json')
        self.assertEqual(response.status_code, 400)


class ClassifyCommandTests(OrganizationTestCase):
    def test_classify_targets_one_organization(self):
        from django.core.management import call_command

        out = io.StringIO()
        call_command('classify_books', '--organization', 'inconnue', stderr=out, stdout=io.StringIO())
        self.assertIn('Organisation inconnue', out.getvalue())
