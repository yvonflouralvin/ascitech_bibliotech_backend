"""Tests de l'API d'administration (`/api/apps/admin/`)."""

import shutil
import tempfile
from io import BytesIO
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from PIL import Image
from rest_framework.test import APIClient

from school.models import Book, Category, Class, Student

User = get_user_model()

API = '/api/apps/admin'


def jpeg(name='couverture.jpg', size=(60, 80)):
    buffer = BytesIO()
    Image.new('RGB', size, (20, 120, 160)).save(buffer, format='JPEG')
    return SimpleUploadedFile(name, buffer.getvalue(), content_type='image/jpeg')


def pdf(name='livre.pdf'):
    return SimpleUploadedFile(name, b'%PDF-1.4\n%%EOF\n', content_type='application/pdf')


def epub(name='livre.epub'):
    return SimpleUploadedFile(name, b'PK\x03\x04epub', content_type='application/epub+zip')


class AdminTestCase(TestCase):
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

        self.staff = User.objects.create_user(
            username='biblio', email='biblio@ecole.cd', password='motdepasse', is_staff=True
        )
        self.superuser = User.objects.create_user(
            username='root', email='root@ecole.cd', password='motdepasse', is_staff=True, is_superuser=True
        )
        self.class_a = Class.objects.create(name='1re A')
        self.class_b = Class.objects.create(name='2e B')
        self.client = APIClient()
        self.client.force_authenticate(self.staff)

    def as_user(self, user):
        self.client.force_authenticate(user)

    def make_book(self, title='Livre', **kwargs):
        return Book.objects.create(
            title=title,
            publish_state=kwargs.pop('publish_state', 'published'),
            book_format=kwargs.pop('book_format', 'pdf'),
            status=kwargs.pop('status', Book.STATUS_DONE),
            **kwargs,
        )


class AccessTests(AdminTestCase):
    def test_anonymous_is_rejected(self):
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(f'{API}/me/').status_code, 401)

    def test_student_account_is_forbidden(self):
        student = User.objects.create_user(username='eleve', email='eleve@ecole.cd', password='motdepasse')
        Student.objects.create(user=student, full_name='Élève', school_class=self.class_a)
        self.as_user(student)
        for url in ('me/', 'stats/', 'books/', 'students/', 'users/'):
            self.assertEqual(self.client.get(f'{API}/{url}').status_code, 403, url)

    def test_inactive_staff_is_forbidden(self):
        self.staff.is_active = False
        self.staff.save()
        self.assertEqual(self.client.get(f'{API}/me/').status_code, 403)

    def test_me_reports_roles(self):
        data = self.client.get(f'{API}/me/').json()
        self.assertEqual(data['email'], 'biblio@ecole.cd')
        self.assertTrue(data['is_staff'])
        self.assertFalse(data['is_superuser'])

    def test_django_admin_is_reserved_to_superusers(self):
        from django.test import Client

        browser = Client()
        browser.force_login(self.staff)
        self.assertEqual(browser.get('/admin/').status_code, 302)
        browser.force_login(self.superuser)
        self.assertEqual(browser.get('/admin/').status_code, 200)


class BookTests(AdminTestCase):
    def test_list_includes_books_not_yet_processed(self):
        self.make_book('Prêt')
        self.make_book('En file', status=Book.STATUS_PENDING)
        self.make_book('Cassé', status=Book.STATUS_ERROR)
        data = self.client.get(f'{API}/books/').json()
        self.assertEqual(data['count'], 3)

    def test_list_filters(self):
        sciences = Category.objects.get(slug='sciences') if Category.objects.filter(slug='sciences').exists() \
            else Category.objects.create(name='Sciences')
        classified = self.make_book('Physique')
        classified.categories.add(sciences)
        classified.allowed_classes.add(self.class_a)
        self.make_book('Brouillon', status=Book.STATUS_ERROR)

        def titles(query):
            return [b['title'] for b in self.client.get(f'{API}/books/?{query}').json()['results']]

        self.assertEqual(titles('search=phys'), ['Physique'])
        self.assertEqual(titles('status=error'), ['Brouillon'])
        self.assertEqual(titles(f'category={sciences.id}'), ['Physique'])
        self.assertEqual(titles('category=none'), ['Brouillon'])
        self.assertEqual(titles(f'class={self.class_a.id}'), ['Physique'])
        self.assertEqual(titles('class=none'), ['Brouillon'])

    def test_create_pdf_with_classes(self):
        response = self.client.post(f'{API}/books/', {
            'title': 'Algèbre',
            'author': 'Équipe de maths',
            'publish_state': 'published',
            'book_format': 'pdf',
            'book_file': pdf(),
            'allowed_classes': [self.class_a.id, self.class_b.id],
        }, format='multipart')
        self.assertEqual(response.status_code, 201, response.content)
        book = Book.objects.get(title='Algèbre')
        self.assertEqual(book.status, Book.STATUS_PENDING)
        self.assertEqual(book.book_file.name, f'books/{book.id}.pdf')
        self.assertTrue((self.tmp / 'media' / book.book_file.name).is_file())
        self.assertEqual(set(book.allowed_classes.values_list('id', flat=True)), {self.class_a.id, self.class_b.id})
        self.assertEqual(response.json()['file_name'], f'{book.id}.pdf')

    def test_file_is_required_on_creation(self):
        response = self.client.post(f'{API}/books/', {
            'title': 'Sans fichier', 'publish_state': 'draft', 'book_format': 'pdf',
        }, format='multipart')
        self.assertEqual(response.status_code, 400)
        self.assertIn('book_file', response.json())

    def test_epub_requires_a_cover_image(self):
        payload = {'title': 'Contes', 'publish_state': 'published', 'book_format': 'epub', 'book_file': epub()}
        response = self.client.post(f'{API}/books/', payload, format='multipart')
        self.assertEqual(response.status_code, 400)
        self.assertIn('cover_image', response.json())

        payload = {**payload, 'book_file': epub(), 'cover_image': jpeg()}
        response = self.client.post(f'{API}/books/', payload, format='multipart')
        self.assertEqual(response.status_code, 201, response.content)
        self.assertTrue(response.json()['has_cover_image'])
        self.assertEqual(response.json()['cover_page'], 0)

    def test_file_must_match_the_format(self):
        response = self.client.post(f'{API}/books/', {
            'title': 'Erreur', 'publish_state': 'draft', 'book_format': 'pdf', 'book_file': epub(),
        }, format='multipart')
        self.assertEqual(response.status_code, 400)
        self.assertIn('book_file', response.json())

    def test_unsupported_file_is_rejected(self):
        response = self.client.post(f'{API}/books/', {
            'title': 'Word', 'publish_state': 'draft', 'book_format': 'pdf',
            'book_file': SimpleUploadedFile('cours.docx', b'PK'),
        }, format='multipart')
        self.assertEqual(response.status_code, 400)

    def test_legacy_numeric_format_stays_editable(self):
        book = self.make_book('Ancien', book_format='numeric')
        response = self.client.patch(f'{API}/books/{book.id}/', {'title': 'Ancien (revu)'}, format='multipart')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['book_format'], 'numeric')

    def test_empty_value_clears_relations(self):
        book = self.make_book()
        book.allowed_classes.add(self.class_a)
        response = self.client.patch(
            f'{API}/books/{book.id}/', {'allowed_classes': ''}, format='multipart'
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(book.allowed_classes.count(), 0)

    def test_untouched_relations_are_kept(self):
        book = self.make_book()
        book.allowed_classes.add(self.class_a)
        self.client.patch(f'{API}/books/{book.id}/', {'title': 'Nouveau titre'}, format='multipart')
        self.assertEqual(book.allowed_classes.count(), 1)

    def test_new_file_requeues_the_book(self):
        book = self.make_book(page=12, processing_error='ancien')
        response = self.client.patch(f'{API}/books/{book.id}/', {'book_file': pdf()}, format='multipart')
        self.assertEqual(response.status_code, 200, response.content)
        book.refresh_from_db()
        self.assertEqual(book.status, Book.STATUS_PENDING)
        self.assertEqual(book.page, 0)
        self.assertIsNone(book.processing_error)

    def test_cover_image_can_be_removed_from_a_pdf(self):
        book = self.make_book(cover_image=jpeg())
        path = self.tmp / 'covers' / book.cover_image.name
        self.assertTrue(path.is_file())
        response = self.client.patch(f'{API}/books/{book.id}/', {'remove_cover_image': 'true'}, format='multipart')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(response.json()['has_cover_image'])
        self.assertFalse(path.exists())

    def test_cover_image_cannot_be_removed_from_an_epub(self):
        book = self.make_book(book_format='epub', cover_image=jpeg())
        response = self.client.patch(f'{API}/books/{book.id}/', {'remove_cover_image': 'true'}, format='multipart')
        self.assertEqual(response.status_code, 400)

    def test_retry_requeues_a_failed_book(self):
        book = self.make_book(status=Book.STATUS_ERROR, processing_error='PDF chiffré')
        response = self.client.post(f'{API}/books/{book.id}/retry/')
        self.assertEqual(response.status_code, 200)
        book.refresh_from_db()
        self.assertEqual(book.status, Book.STATUS_PENDING)
        self.assertIsNone(book.processing_error)

    def test_retry_refuses_a_book_being_processed(self):
        book = self.make_book(status=Book.STATUS_PROCESSING)
        self.assertEqual(self.client.post(f'{API}/books/{book.id}/retry/').status_code, 409)

    def test_delete_removes_source_pages_and_cover(self):
        book = self.make_book(book_file=pdf(), cover_image=jpeg())
        pages = self.tmp / 'content' / str(book.id)
        pages.mkdir(parents=True)
        (pages / 'content_001.txt').write_text('x')
        source = self.tmp / 'media' / book.book_file.name
        cover = self.tmp / 'covers' / book.cover_image.name
        self.assertTrue(source.is_file() and cover.is_file())

        self.assertEqual(self.client.delete(f'{API}/books/{book.id}/').status_code, 204)
        self.assertFalse(Book.objects.filter(id=book.id).exists())
        self.assertFalse(source.exists())
        self.assertFalse(cover.exists())
        self.assertFalse(pages.exists())

    def test_bulk_clear_categories_and_delete(self):
        category = Category.objects.create(name='Test bulk')
        first, second = self.make_book('Un'), self.make_book('Deux')
        first.categories.add(category)
        second.categories.add(category)
        response = self.client.post(f'{API}/books/bulk/', {
            'action': 'clear_categories', 'ids': [str(first.id), str(second.id)],
        }, format='json')
        self.assertEqual(response.json()['count'], 2)
        self.assertEqual(category.books.count(), 0)

        response = self.client.post(f'{API}/books/bulk/', {'action': 'delete', 'ids': [str(first.id)]}, format='json')
        self.assertEqual(response.json()['count'], 1)
        self.assertEqual(Book.objects.count(), 1)

    def test_bulk_rejects_bad_input(self):
        self.assertEqual(self.client.post(f'{API}/books/bulk/', {'action': 'delete', 'ids': ['x']},
                                          format='json').status_code, 400)
        self.assertEqual(self.client.post(f'{API}/books/bulk/', {'action': 'nope', 'ids': []},
                                          format='json').status_code, 400)

    def test_cover_returns_image_bytes(self):
        book = self.make_book(cover_image=jpeg(size=(600, 800)))
        response = self.client.get(f'{API}/books/{book.id}/cover/?width=120')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'image/jpeg')
        self.assertEqual(Image.open(BytesIO(response.content)).width, 120)

    def test_cover_is_404_without_any_image(self):
        book = self.make_book(cover_page=0)
        self.assertEqual(self.client.get(f'{API}/books/{book.id}/cover/').status_code, 404)


class ClassAndCategoryTests(AdminTestCase):
    def test_class_crud_with_counts(self):
        user = User.objects.create_user(username='e', email='e@ecole.cd', password='motdepasse')
        Student.objects.create(user=user, full_name='E', school_class=self.class_a)
        self.make_book().allowed_classes.add(self.class_a)

        rows = {c['name']: c for c in self.client.get(f'{API}/classes/').json()}
        self.assertEqual(rows['1re A']['student_count'], 1)
        self.assertEqual(rows['1re A']['book_count'], 1)

        created = self.client.post(f'{API}/classes/', {'name': '3e C'}, format='json')
        self.assertEqual(created.status_code, 201)
        duplicate = self.client.post(f'{API}/classes/', {'name': '3E c'}, format='json')
        self.assertEqual(duplicate.status_code, 400)
        self.assertEqual(duplicate.json()['name'], ["Une classe porte déjà ce nom."])

        self.client.delete(f'{API}/classes/{self.class_a.id}/')
        self.assertIsNone(Student.objects.get(user=user).school_class)

    def test_category_slug_is_generated_and_read_only(self):
        response = self.client.post(f'{API}/categories/', {'name': 'Éducation civique', 'order': 5, 'slug': 'x'},
                                    format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()['slug'], 'education-civique')


class StudentTests(AdminTestCase):
    def create(self, **overrides):
        payload = {
            'full_name': 'Amani Kabila', 'email': 'amani@ecole.cd', 'username': 'amani',
            'password': 'secret12', 'school_class': self.class_a.id, **overrides,
        }
        return self.client.post(f'{API}/students/', payload, format='json')

    def test_create_student_and_account(self):
        response = self.create()
        self.assertEqual(response.status_code, 201, response.content)
        user = User.objects.get(email='amani@ecole.cd')
        self.assertTrue(user.check_password('secret12'))
        self.assertEqual(user.student_profile.school_class, self.class_a)
        self.assertNotIn('password', response.json())

    def test_password_is_required_on_creation(self):
        self.assertEqual(self.create(password='').status_code, 400)

    def test_duplicate_email_is_rejected_case_insensitively(self):
        self.create()
        response = self.create(email='AMANI@ecole.cd', username='autre')
        self.assertEqual(response.status_code, 400)
        self.assertIn('email', response.json())

    def test_update_keeps_password_when_blank(self):
        student_id = self.create().json()['id']
        response = self.client.patch(f'{API}/students/{student_id}/', {
            'full_name': 'Amani K.', 'password': '', 'school_class': self.class_b.id,
        }, format='json')
        self.assertEqual(response.status_code, 200, response.content)
        user = User.objects.get(email='amani@ecole.cd')
        self.assertTrue(user.check_password('secret12'))
        self.assertEqual(user.full_name, 'Amani K.')
        self.assertEqual(response.json()['school_class_name'], '2e B')

    def test_delete_student_deletes_the_account(self):
        student_id = self.create().json()['id']
        self.assertEqual(self.client.delete(f'{API}/students/{student_id}/').status_code, 204)
        self.assertFalse(User.objects.filter(email='amani@ecole.cd').exists())

    def test_filters(self):
        self.create()
        self.create(full_name='Bola', email='bola@ecole.cd', username='bola', school_class=None)
        names = lambda q: [s['full_name'] for s in self.client.get(f'{API}/students/?{q}').json()['results']]  # noqa: E731
        self.assertEqual(names('search=bola'), ['Bola'])
        self.assertEqual(names('class=none'), ['Bola'])
        self.assertEqual(names(f'class={self.class_a.id}'), ['Amani Kabila'])


class StudentImportTests(AdminTestCase):
    def upload(self, text, dry_run=True, encoding='utf-8'):
        file = SimpleUploadedFile('eleves.csv', text.encode(encoding), content_type='text/csv')
        return self.client.post(f'{API}/students/import/', {'file': file, 'dry_run': str(dry_run).lower()},
                                format='multipart')

    def test_dry_run_writes_nothing(self):
        response = self.upload('Nom;Email;Classe\nAmani;amani@ecole.cd;1re a\n')
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        self.assertEqual(data['error_count'], 0)
        self.assertEqual(data['rows'][0]['school_class_name'], '1re A')
        self.assertEqual(data['rows'][0]['username'], 'amani')
        self.assertNotIn('password', data['rows'][0])
        self.assertFalse(User.objects.filter(email='amani@ecole.cd').exists())

    def test_import_creates_accounts_and_returns_passwords(self):
        text = 'Nom complet,E-mail,Classe,Mot de passe\nAmani,amani@ecole.cd,1re A,\nBola,bola@ecole.cd,2e B,bolabola\n'
        response = self.upload(text, dry_run=False)
        self.assertEqual(response.status_code, 200, response.content)
        rows = response.json()['rows']
        self.assertEqual(response.json()['created'], 2)
        self.assertTrue(rows[0]['password_generated'])
        amani = User.objects.get(email='amani@ecole.cd')
        self.assertTrue(amani.check_password(rows[0]['password']))
        self.assertTrue(User.objects.get(email='bola@ecole.cd').check_password('bolabola'))
        self.assertEqual(amani.student_profile.school_class, self.class_a)

    def test_any_error_blocks_the_whole_import(self):
        User.objects.create_user(username='pris', email='pris@ecole.cd', password='motdepasse')
        text = 'nom;email;classe\nOk;ok@ecole.cd;1re A\nDoublon;pris@ecole.cd;1re A\nInconnu;x@ecole.cd;9e Z\n'
        response = self.upload(text, dry_run=False)
        self.assertEqual(response.status_code, 400)
        data = response.json()
        self.assertEqual(data['error_count'], 2)
        self.assertEqual(data['rows'][1]['line'], 3)
        self.assertFalse(User.objects.filter(email='ok@ecole.cd').exists())

    def test_duplicates_inside_the_file(self):
        response = self.upload('nom;email\nA;a@ecole.cd\nB;A@ecole.cd\n')
        self.assertEqual(response.json()['error_count'], 1)

    def test_generated_usernames_are_unique(self):
        User.objects.create_user(username='amani', email='autre@ecole.cd', password='motdepasse')
        rows = self.upload('nom;email\nA;amani@ecole.cd\nB;amani@lycee.cd\n').json()['rows']
        self.assertEqual([r['username'] for r in rows], ['amani2', 'amani3'])

    def test_windows_1252_file_from_excel(self):
        response = self.upload('Nom;Email\nÉlodie Mbuyi;elodie@ecole.cd\n', encoding='cp1252')
        self.assertEqual(response.json()['rows'][0]['full_name'], 'Élodie Mbuyi')

    def test_missing_columns_are_reported(self):
        response = self.upload('prenom;classe\nA;1re A\n')
        self.assertEqual(response.status_code, 400)
        self.assertIn('email', response.json()['detail'])


class UserTests(AdminTestCase):
    def setUp(self):
        super().setUp()
        self.plain = User.objects.create_user(username='parent', email='parent@ecole.cd', password='motdepasse')

    def test_staff_manages_regular_accounts(self):
        response = self.client.patch(f'{API}/users/{self.plain.id}/', {'is_active': False, 'password': 'nouveau1'},
                                     format='json')
        self.assertEqual(response.status_code, 200, response.content)
        self.plain.refresh_from_db()
        self.assertFalse(self.plain.is_active)
        self.assertTrue(self.plain.check_password('nouveau1'))

    def test_staff_cannot_grant_admin_rights(self):
        response = self.client.patch(f'{API}/users/{self.plain.id}/', {'is_staff': True}, format='json')
        self.assertEqual(response.status_code, 403)
        response = self.client.post(f'{API}/users/', {
            'email': 'n@ecole.cd', 'username': 'n', 'password': 'motdepasse', 'is_staff': True,
        }, format='json')
        self.assertEqual(response.status_code, 403)

    def test_staff_cannot_touch_another_admin(self):
        response = self.client.patch(f'{API}/users/{self.superuser.id}/', {'password': 'pirate12'}, format='json')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.delete(f'{API}/users/{self.superuser.id}/').status_code, 403)

    def test_superuser_grants_admin_rights(self):
        self.as_user(self.superuser)
        response = self.client.patch(f'{API}/users/{self.plain.id}/', {'is_staff': True}, format='json')
        self.assertEqual(response.status_code, 200)
        self.plain.refresh_from_db()
        self.assertTrue(self.plain.is_staff)

    def test_nobody_locks_themselves_out(self):
        self.as_user(self.superuser)
        for field in ('is_active', 'is_staff', 'is_superuser'):
            response = self.client.patch(f'{API}/users/{self.superuser.id}/', {field: False}, format='json')
            self.assertEqual(response.status_code, 400, field)
        self.assertEqual(self.client.delete(f'{API}/users/{self.superuser.id}/').status_code, 400)

    def test_role_filter(self):
        Student.objects.create(user=self.plain, full_name='P')
        emails = lambda role: {u['email'] for u in self.client.get(f'{API}/users/?role={role}').json()['results']}  # noqa: E731
        self.assertEqual(emails('admin'), {'biblio@ecole.cd', 'root@ecole.cd'})
        self.assertEqual(emails('student'), {'parent@ecole.cd'})


class LanguageTests(AdminTestCase):
    def test_admin_errors_are_in_french(self):
        response = self.client.post(f'{API}/students/', {'email': 'pas-un-email'}, format='json')
        self.assertEqual(response.json()['full_name'], ['Ce champ est obligatoire.'])

    def test_student_api_keeps_its_language(self):
        self.client.post(f'{API}/students/', {}, format='json')
        self.client.force_authenticate(None)
        response = self.client.get('/api/apps/books/')
        self.assertIn('Authentication credentials', response.json()['detail'])


class StatsTests(AdminTestCase):
    def test_dashboard_counts(self):
        self.make_book('Ok').allowed_classes.add(self.class_a)
        self.make_book('Cassé', status=Book.STATUS_ERROR)
        data = self.client.get(f'{API}/stats/').json()
        self.assertEqual(data['books']['total'], 2)
        self.assertEqual(data['books']['by_status']['error'], 1)
        self.assertEqual(data['books']['without_classes'], 1)
        self.assertEqual(data['errors'][0]['title'], 'Cassé')
        self.assertEqual(data['admins'], 2)
