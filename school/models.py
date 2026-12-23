from django.db import models
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.storage import FileSystemStorage
from django.core.validators import FileExtensionValidator
from django.utils.deconstruct import deconstructible
import uuid
import os
from django.utils.text import slugify

from organizations.models import OrganizationOwned, default_organization

User = get_user_model()

def book_file_upload_path(instance, filename):
    """
    Renomme le fichier avec l'ID du livre (UUID)
    ex: books/<uuid>.pdf
    """
    ext = os.path.splitext(filename)[1]  # .pdf, .epub, etc.
    return f'books/{instance.id}{ext}'

COVER_IMAGE_EXTENSIONS = ['jpg', 'jpeg', 'png', 'webp']
COVER_IMAGE_MAX_BYTES = 5 * 1024 * 1024


@deconstructible
class CoverImageStorage(FileSystemStorage):
    """Stockage des pages de garde dans `BOOKS_COVER_ROOT`.

    Le dossier est lu a chaque acces plutot que fige au chargement du modele,
    pour suivre `override_settings` dans les tests. Pas d'URL publique : les
    images passent par `/cover/`, qui applique le controle d'acces.
    """

    @property
    def base_location(self):
        return settings.BOOKS_COVER_ROOT

    @property
    def location(self):
        return os.path.abspath(settings.BOOKS_COVER_ROOT)

    @property
    def base_url(self):
        return None


def cover_image_upload_path(instance, filename):
    """`<uuid>.<ext>` : une seule page de garde par livre."""
    ext = os.path.splitext(filename)[1].lower()
    return f'{instance.id}{ext}'


def validate_cover_size(image):
    if image.size > COVER_IMAGE_MAX_BYTES:
        raise ValidationError(
            "L'image dépasse 5 Mo. Réduisez-la avant de l'envoyer "
            "(une largeur de 1200 pixels suffit)."
        )


class Class(OrganizationOwned, models.Model):
    organization = models.ForeignKey(
        'organizations.Organization', on_delete=models.PROTECT, related_name='classes',
        verbose_name="Organisation",
    )
    name = models.CharField(max_length=100)
    description = models.TextField(blank=True, null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['organization', 'name'], name='class_name_per_organization'),
        ]

    def __str__(self):
        return self.name

class Student(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='student_profile')
    school_class = models.ForeignKey(Class, on_delete=models.SET_NULL, null=True, blank=True, related_name='students')
    full_name = models.CharField(max_length=255)

    def __str__(self):
        return f"{self.full_name} ({self.user.email})"


class Category(OrganizationOwned, models.Model):
    """Domaine thematique d'un livre.

    La liste est administrable : les neuf categories initiales sont creees par
    une migration de donnees, mais l'administration peut en ajouter. L'ordre
    d'affichage est porte par `order` et non par l'alphabet, afin de conserver
    le classement retenu (les sciences en tete, les ouvrages de reference en
    fin de liste).
    """

    organization = models.ForeignKey(
        'organizations.Organization', on_delete=models.PROTECT, related_name='categories',
        verbose_name="Organisation",
    )
    name = models.CharField(max_length=120, verbose_name="Nom")
    slug = models.SlugField(max_length=140, blank=True)
    description = models.TextField(blank=True, null=True)
    order = models.PositiveSmallIntegerField(
        default=100,
        verbose_name="Ordre d'affichage",
        help_text="Les valeurs les plus basses apparaissent en premier.",
    )

    class Meta:
        verbose_name = 'Categorie'
        verbose_name_plural = 'Categories'
        ordering = ['order', 'name']
        constraints = [
            models.UniqueConstraint(fields=['organization', 'name'], name='category_name_per_organization'),
            models.UniqueConstraint(fields=['organization', 'slug'], name='category_slug_per_organization'),
        ]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        # Le slug identifie la categorie cote client (filtre du catalogue) :
        # il est derive du nom une seule fois, puis reste stable meme si le
        # libelle est retouche, pour ne pas invalider les liens existants.
        if not self.slug and self.name:
            base_slug = slugify(self.name)
            slug = base_slug
            counter = 1
            if self.organization_id is None:
                self.organization_id = default_organization()
            siblings = Category.objects.filter(organization_id=self.organization_id)
            while siblings.filter(slug=slug).exclude(pk=self.pk).exists():
                slug = f"{base_slug}-{counter}"
                counter += 1
            self.slug = slug

        super().save(*args, **kwargs)


class Book(OrganizationOwned, models.Model):
    PUBLISH_STATE_CHOICES = [
        ('draft', 'Draft'),
        ('published', 'Published'),
        ('archived', 'Archived'),
    ]

    BOOK_FORMAT_CHOICES = [
        ('pdf', 'PDF'),
        ('epub', 'EPUB'),
        ('audiobook', 'Audiobook'),
        ('paper', 'Paper'),
    ]

    # Constantes nommees : evitent les chaines en dur dans les vues et le
    # pipeline de traitement. Simples attributs de classe, sans impact sur le
    # schema ni sur les migrations.
    STATUS_PENDING = 'pending'
    STATUS_PROCESSING = 'processing'
    STATUS_DONE = 'done'
    STATUS_ERROR = 'error'

    STATUS_CHOICES = [
        (STATUS_PENDING, 'Pending'),
        (STATUS_PROCESSING, 'Processing'),
        (STATUS_DONE, 'Done'),
        (STATUS_ERROR, 'Error'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        'organizations.Organization', on_delete=models.PROTECT, related_name='books',
        verbose_name="Organisation",
    )
    title = models.CharField(max_length=500, null=False, blank=False)
    author = models.CharField(max_length=500, blank=True, null=True)
    description = models.TextField(blank=True, null=True)
    slug = models.SlugField(max_length=500, unique=True)
    publish_state = models.CharField(max_length=10, choices=PUBLISH_STATE_CHOICES, null=False, blank=False)
    publication_date = models.DateField(blank=True, null=True)
    
    # ✅ Valeur par défaut si non fourni
    page = models.PositiveIntegerField(default=0)

    book_format = models.CharField(max_length=10, choices=BOOK_FORMAT_CHOICES, null=False, blank=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # ✅ Nouveau champ fichier
    book_file = models.FileField(
        upload_to=book_file_upload_path,
        blank=True,
        null=True
    )

    # ✅ Nouveau champ pour stocker les erreurs de traitement (Markdown)
    processing_error = models.TextField(
        blank=True,
        null=True,
        help_text="Erreur de traitement (format Markdown)"
    )

    # Nouvelle relation Many-to-Many pour les classes
    allowed_classes = models.ManyToManyField('Class', blank=True, related_name='accessible_books')

    # Domaines thematiques. Un ouvrage peut en couvrir plusieurs (un manuel de
    # robotique pedagogique releve autant de la technologie que des sciences),
    # d'ou une relation multiple plutot qu'un rayon unique. Le champ reste
    # facultatif : un livre non classe apparait dans « Tout le catalogue ».
    categories = models.ManyToManyField(
        'Category',
        blank=True,
        related_name='books',
        verbose_name="Categories",
    )

    # ✅ Nouveau champ status
    status = models.CharField(
        max_length=10,
        choices=STATUS_CHOICES,
        default='pending'
    )

    # Champs pour le lien temporaire
    download_token = models.CharField(max_length=255, blank=True, null=True)
    download_token_expires_at = models.DateTimeField(blank=True, null=True)

    # Page utilisee comme couverture dans le catalogue.
    # 0 = aucune page exploitable : le client affiche une couverture generee
    # (degrade, titre, auteur). C'est le cas des EPUB, dont la conversion en
    # images commence par des pages blanches.
    cover_page = models.PositiveIntegerField(
        default=1,
        verbose_name="Page de couverture",
        help_text=(
            "Numero de la page a utiliser comme couverture. "
            "0 pour afficher une couverture generee automatiquement."
        ),
    )

    # Page de garde fournie par l'operateur. Prioritaire sur `cover_page` :
    # c'est la seule couverture fiable des EPUB, dont la conversion en images
    # commence par des pages blanches. Obligatoire pour un EPUB (voir `clean`),
    # facultative pour les autres formats.
    cover_image = models.ImageField(
        upload_to=cover_image_upload_path,
        storage=CoverImageStorage(),
        blank=True,
        null=True,
        validators=[
            FileExtensionValidator(COVER_IMAGE_EXTENSIONS),
            validate_cover_size,
        ],
        verbose_name="Page de garde",
        help_text=(
            "Image JPEG, PNG ou WebP, 5 Mo maximum. "
            "Obligatoire pour un EPUB, facultative pour un PDF."
        ),
    )

    class Meta:
        verbose_name = 'Book'
        verbose_name_plural = 'Books'

    def __str__(self):
        return self.title

    def clean(self):
        super().clean()
        if self.book_format == 'epub' and not self.cover_image:
            raise ValidationError({
                'cover_image': (
                    "La page de garde est obligatoire pour un livre EPUB : "
                    "sans elle, le catalogue n'affiche qu'une couverture générée."
                ),
            })

    @staticmethod
    def _delete_file(field_file):
        try:
            path = field_file.path
        except (ValueError, NotImplementedError):
            return
        if os.path.isfile(path):
            os.remove(path)

    def save(self, *args, **kwargs):
        # Un EPUB n'a pas de page de garde exploitable : sa couverture est
        # generee par defaut. La valeur reste modifiable dans l'administration.
        if self._state.adding and self.book_format == 'epub' and self.cover_page == 1:
            self.cover_page = 0

        # ✅ Générer le slug automatiquement si absent
        if not self.slug and self.title:
            base_slug = slugify(self.title)
            slug = base_slug
            counter = 1
            while Book.objects.filter(slug=slug).exclude(pk=self.pk).exists():
                slug = f"{base_slug}-{counter}"
                counter += 1
            self.slug = slug

        if self.pk:
            try:
                old = Book.objects.get(pk=self.pk)
                if old.book_file and old.book_file != self.book_file:
                    if os.path.isfile(old.book_file.path):
                        os.remove(old.book_file.path)
                # Remplacee ou retiree : l'ancienne image est supprimee AVANT
                # l'enregistrement, pour que la nouvelle reprenne le nom
                # `<uuid>.<ext>` au lieu d'un nom suffixe aleatoirement.
                if old.cover_image and old.cover_image != self.cover_image:
                    self._delete_file(old.cover_image)
            except Book.DoesNotExist:
                pass

        super().save(*args, **kwargs)

class BookPage(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    title = models.TextField(null=False, blank=False)
    content = models.TextField(null=False, blank=False)
    order = models.PositiveIntegerField(null=False, blank=False)
    book = models.ForeignKey(
        Book,
        on_delete=models.CASCADE,
        related_name='pages',
        db_column='book_id'
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta: 
        verbose_name = 'Book Page'
        verbose_name_plural = 'Book Pages'
        ordering = ['order']

    def __str__(self):
        return f"{self.title} (Page {self.order})"


@receiver(post_delete, sender=Book)
def delete_cover_image(sender, instance, **kwargs):
    """Supprime la page de garde avec le livre, y compris en suppression groupee
    depuis l'administration (qui n'appelle pas `Book.delete`)."""
    if instance.cover_image:
        Book._delete_file(instance.cover_image)
