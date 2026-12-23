"""Serializers de l'administration.

Champs toujours enumeres explicitement (voir CLAUDE.md : jamais `__all__`).
"""

import os

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils.text import slugify
from django.core.validators import FileExtensionValidator
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from organizations.models import DEFAULT_CATEGORIES, Organization
from school.models import (
    COVER_IMAGE_EXTENSIONS,
    Book,
    Category,
    Class,
    Student,
    validate_cover_size,
)

User = get_user_model()

#: Extensions que le processeur sait convertir (voir `detect_source_file`).
BOOK_FILE_FORMATS = {'.pdf': 'pdf', '.epub': 'epub'}

MIN_PASSWORD_LENGTH = 6


def validate_password_length(value):
    if value and len(value) < MIN_PASSWORD_LENGTH:
        raise serializers.ValidationError(
            f"Le mot de passe doit contenir au moins {MIN_PASSWORD_LENGTH} caractères."
        )
    return value


def current_organization(serializer):
    """Organisation de la requete (posee par `AdminViewMixin`)."""
    organization = serializer.context.get('organization')
    if organization is None and serializer.instance is not None:
        organization = getattr(serializer.instance, 'organization', None)
    return organization


def check_unique_in_organization(serializer, queryset, field, value, message):
    """Unicite insensible a la casse, limitee a l'organisation courante."""
    taken = queryset.filter(organization=current_organization(serializer), **{f'{field}__iexact': value})
    if serializer.instance is not None:
        taken = taken.exclude(pk=serializer.instance.pk)
    if taken.exists():
        raise serializers.ValidationError(message)
    return value


# --- Livres ------------------------------------------------------------------


class BookSerializer(serializers.ModelSerializer):
    """Fiche complete d'un livre, en lecture comme en ecriture.

    `book_file` et `cover_image` ne sont acceptes qu'en ecriture : le client
    lit `file_name`, `has_cover_image` et l'URL de vignette `cover/`.
    """

    book_file = serializers.FileField(write_only=True, required=False)
    cover_image = serializers.ImageField(
        write_only=True,
        required=False,
        validators=[FileExtensionValidator(COVER_IMAGE_EXTENSIONS), validate_cover_size],
    )
    remove_cover_image = serializers.BooleanField(write_only=True, required=False, default=False)

    file_name = serializers.SerializerMethodField()
    file_size = serializers.SerializerMethodField()
    has_cover_image = serializers.SerializerMethodField()
    cover_source = serializers.SerializerMethodField()

    allowed_classes = serializers.PrimaryKeyRelatedField(
        many=True, queryset=Class.objects.all(), required=False
    )
    categories = serializers.PrimaryKeyRelatedField(
        many=True, queryset=Category.objects.all(), required=False
    )

    class Meta:
        model = Book
        fields = [
            'id',
            'title',
            'author',
            'description',
            'slug',
            'publish_state',
            'publication_date',
            'book_format',
            'book_file',
            'file_name',
            'file_size',
            'page',
            'status',
            'processing_error',
            'allowed_classes',
            'categories',
            'cover_page',
            'cover_image',
            'remove_cover_image',
            'has_cover_image',
            'cover_source',
            'created_at',
            'updated_at',
        ]
        read_only_fields = [
            'id',
            'slug',
            'page',
            'status',
            'processing_error',
            'created_at',
            'updated_at',
        ]

    def get_fields(self):
        fields = super().get_fields()
        # Seules les classes et domaines de l'organisation sont acceptes : un
        # identifiant d'un autre etablissement est refuse comme inexistant.
        organization = current_organization(self)
        fields['allowed_classes'].child_relation.queryset = Class.objects.filter(organization=organization)
        fields['categories'].child_relation.queryset = Category.objects.filter(organization=organization)
        # La valeur historique `numeric` (68 livres sur 72) n'est pas dans les
        # choix du modele : elle doit rester lisible et reenregistrable.
        fields['book_format'] = serializers.ChoiceField(
            choices=Book.BOOK_FORMAT_CHOICES + [('numeric', 'Numérique (ancien)')],
        )
        return fields

    def get_file_name(self, obj):
        return os.path.basename(obj.book_file.name) if obj.book_file else None

    def get_file_size(self, obj):
        if not obj.book_file:
            return None
        try:
            return obj.book_file.size
        except (OSError, ValueError):
            return None

    def get_has_cover_image(self, obj):
        return bool(obj.cover_image)

    def get_cover_source(self, obj):
        if obj.cover_image:
            return 'image'
        if obj.cover_page == 0:
            return 'generated'
        return 'page'

    def validate_book_file(self, value):
        ext = os.path.splitext(value.name)[1].lower()
        if ext not in BOOK_FILE_FORMATS:
            raise serializers.ValidationError(
                "Seuls les fichiers PDF et EPUB peuvent être convertis."
            )
        return value

    def validate(self, attrs):
        instance = self.instance
        book_format = attrs.get('book_format', getattr(instance, 'book_format', None))
        book_file = attrs.get('book_file')

        if book_file is not None and book_format in BOOK_FILE_FORMATS.values():
            expected = BOOK_FILE_FORMATS[os.path.splitext(book_file.name)[1].lower()]
            if expected != book_format:
                raise serializers.ValidationError({
                    'book_file': (
                        f"Le fichier est un {expected.upper()} alors que le format "
                        f"choisi est {book_format.upper()}."
                    ),
                })

        if instance is None and book_file is None:
            raise serializers.ValidationError({'book_file': "Le fichier du livre est obligatoire."})

        # Meme regle que `Book.clean` : un EPUB sans page de garde n'aurait
        # qu'une couverture generee dans le catalogue.
        removing = attrs.get('remove_cover_image', False)
        has_cover = 'cover_image' in attrs or (
            instance is not None and bool(instance.cover_image) and not removing
        )
        if book_format == 'epub' and not has_cover:
            raise serializers.ValidationError({
                'cover_image': "La page de garde est obligatoire pour un livre EPUB.",
            })
        return attrs

    def _apply_files(self, book, validated_data):
        if validated_data.pop('remove_cover_image', False) and 'cover_image' not in validated_data:
            book.cover_image = None

    def create(self, validated_data):
        validated_data.pop('remove_cover_image', None)
        with transaction.atomic():
            return super().create(validated_data)

    def update(self, instance, validated_data):
        self._apply_files(instance, validated_data)
        if 'book_file' in validated_data:
            # Nouveau fichier : le processeur doit le convertir a nouveau.
            # Sans cela, le catalogue continuerait d'afficher les anciennes pages.
            instance.status = Book.STATUS_PENDING
            instance.processing_error = None
            instance.page = 0
        with transaction.atomic():
            return super().update(instance, validated_data)


class BookListSerializer(serializers.ModelSerializer):
    """Ligne de la liste : les relations sont resumees par leur nom."""

    categories = serializers.SerializerMethodField()
    allowed_classes = serializers.SerializerMethodField()
    has_cover_image = serializers.SerializerMethodField()

    class Meta:
        model = Book
        fields = [
            'id',
            'title',
            'author',
            'book_format',
            'publish_state',
            'status',
            'page',
            'cover_page',
            'has_cover_image',
            'categories',
            'allowed_classes',
            'created_at',
            'updated_at',
        ]
        read_only_fields = fields

    def get_categories(self, obj):
        return [{'id': c.id, 'name': c.name} for c in obj.categories.all()]

    def get_allowed_classes(self, obj):
        return [{'id': c.id, 'name': c.name} for c in obj.allowed_classes.all()]

    def get_has_cover_image(self, obj):
        return bool(obj.cover_image)


# --- Classes et categories --------------------------------------------------


class ClassSerializer(serializers.ModelSerializer):
    student_count = serializers.IntegerField(read_only=True)
    book_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Class
        fields = ['id', 'name', 'description', 'student_count', 'book_count']
        # L'unicite du modele (organisation, nom) est verifiee a la main,
        # insensible a la casse, avec un message clair.
        validators = []

    def validate_name(self, value):
        return check_unique_in_organization(self, Class.objects, 'name', value, "Une classe porte déjà ce nom.")


class CategorySerializer(serializers.ModelSerializer):
    book_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Category
        fields = ['id', 'name', 'slug', 'description', 'order', 'book_count']
        read_only_fields = ['slug']
        validators = []

    def validate_name(self, value):
        return check_unique_in_organization(self, Category.objects, 'name', value, "Un domaine porte déjà ce nom.")


# --- Eleves ------------------------------------------------------------------


class StudentSerializer(serializers.ModelSerializer):
    """Eleve et compte de connexion, crees ou modifies ensemble.

    Reprend `StudentAdminForm` : mot de passe obligatoire a la creation,
    facultatif ensuite (vide = inchange).
    """

    email = serializers.EmailField(source='user.email')
    username = serializers.CharField(source='user.username', max_length=150)
    is_active = serializers.BooleanField(source='user.is_active', required=False)
    last_login = serializers.DateTimeField(source='user.last_login', read_only=True)
    password = serializers.CharField(
        write_only=True, required=False, allow_blank=True, trim_whitespace=False,
        validators=[validate_password_length],
    )
    school_class = serializers.PrimaryKeyRelatedField(
        queryset=Class.objects.all(), allow_null=True, required=False
    )
    school_class_name = serializers.CharField(source='school_class.name', read_only=True, default=None)

    class Meta:
        model = Student
        fields = [
            'id',
            'full_name',
            'email',
            'username',
            'password',
            'is_active',
            'school_class',
            'school_class_name',
            'last_login',
        ]

    def _current_user(self):
        return self.instance.user if self.instance is not None else None

    def get_fields(self):
        fields = super().get_fields()
        fields['school_class'].queryset = Class.objects.filter(organization=self._organization())
        return fields

    def _organization(self):
        organization = self.context.get('organization')
        if organization is None and self.instance is not None:
            organization = self.instance.user.organization
        return organization

    def _check_unique(self, field, value, message):
        taken = User.objects.filter(organization=self._organization(), **{f'{field}__iexact': value})
        current = self._current_user()
        if current is not None:
            taken = taken.exclude(pk=current.pk)
        if taken.exists():
            raise serializers.ValidationError({field: message})

    def validate(self, attrs):
        user_data = attrs.get('user', {})
        if 'email' in user_data:
            self._check_unique('email', user_data['email'], "Cet email est déjà utilisé par un autre compte.")
        if 'username' in user_data:
            self._check_unique('username', user_data['username'], "Ce nom d'utilisateur est déjà pris.")
        if self.instance is None and not attrs.get('password'):
            raise serializers.ValidationError({'password': "Le mot de passe est obligatoire à la création."})
        return attrs

    @transaction.atomic
    def create(self, validated_data):
        user_data = validated_data.pop('user')
        password = validated_data.pop('password')
        # create_user hache le mot de passe.
        user = User.objects.create_user(
            organization=self._organization(),
            username=user_data['username'],
            email=user_data['email'],
            password=password,
            full_name=validated_data.get('full_name'),
            is_active=user_data.get('is_active', True),
        )
        return Student.objects.create(user=user, **validated_data)

    @transaction.atomic
    def update(self, instance, validated_data):
        user_data = validated_data.pop('user', {})
        password = validated_data.pop('password', '')
        user = instance.user
        for attr, value in user_data.items():
            setattr(user, attr, value)
        if 'full_name' in validated_data:
            user.full_name = validated_data['full_name']
        if password:
            user.set_password(password)
        user.save()
        return super().update(instance, validated_data)


# --- Comptes -----------------------------------------------------------------


class UserSerializer(serializers.ModelSerializer):
    password = serializers.CharField(
        write_only=True, required=False, allow_blank=True, trim_whitespace=False,
        validators=[validate_password_length],
    )
    is_student = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = [
            'id',
            'email',
            'username',
            'full_name',
            'password',
            'is_active',
            'is_staff',
            'is_superuser',
            'is_student',
            'last_login',
            'date_joined',
        ]
        read_only_fields = ['last_login', 'date_joined']

    def get_is_student(self, obj):
        return hasattr(obj, 'student_profile')

    def get_validators(self):
        # Unicite (organisation, email/nom) verifiee ci-dessous, sans casse.
        return []

    def validate_email(self, value):
        return check_unique_in_organization(
            self, User.objects, 'email', value, "Cet email est déjà utilisé par un autre compte."
        )

    def validate_username(self, value):
        return check_unique_in_organization(
            self, User.objects, 'username', value, "Ce nom d'utilisateur est déjà pris."
        )

    def validate(self, attrs):
        actor = self.context['request'].user
        target = self.instance

        grants_privilege = attrs.get('is_staff') or attrs.get('is_superuser')
        touches_flags = any(
            key in attrs and attrs[key] != getattr(target, key, False)
            for key in ('is_staff', 'is_superuser')
        )
        target_is_privileged = target is not None and (target.is_staff or target.is_superuser)

        if not actor.is_superuser and (grants_privilege or touches_flags or target_is_privileged):
            raise PermissionDenied(
                "Seul un super-administrateur peut gérer les comptes administrateur."
            )

        if target is not None and target.pk == actor.pk:
            for key in ('is_active', 'is_staff', 'is_superuser'):
                if key in attrs and not attrs[key] and getattr(target, key):
                    raise serializers.ValidationError({
                        key: "Vous ne pouvez pas retirer ce droit à votre propre compte.",
                    })

        if target is None and not attrs.get('password'):
            raise serializers.ValidationError({'password': "Le mot de passe est obligatoire à la création."})
        return attrs

    def create(self, validated_data):
        password = validated_data.pop('password')
        return User.objects.create_user(
            password=password, organization=current_organization(self), **validated_data
        )

    def update(self, instance, validated_data):
        password = validated_data.pop('password', '')
        user = super().update(instance, validated_data)
        if password:
            user.set_password(password)
            user.save(update_fields=['password'])
        return user


class OrganizationRefSerializer(serializers.ModelSerializer):
    class Meta:
        model = Organization
        fields = ['id', 'name', 'slug']
        read_only_fields = fields


class MeSerializer(serializers.ModelSerializer):
    organization = OrganizationRefSerializer(read_only=True)

    class Meta:
        model = User
        fields = ['id', 'email', 'username', 'full_name', 'is_staff', 'is_superuser', 'organization']
        read_only_fields = fields


# --- Organisations -----------------------------------------------------------


class OrganizationSerializer(serializers.ModelSerializer):
    """Organisation, avec a la creation ses domaines et son premier administrateur.

    `seed_categories` copie les neuf domaines de depart. `admin_*` cree, si
    fourni, un compte administrateur de l'organisation (non super-admin).
    """

    slug = serializers.SlugField(max_length=60, required=False, allow_blank=True)
    user_count = serializers.IntegerField(read_only=True)
    student_count = serializers.IntegerField(read_only=True)
    book_count = serializers.IntegerField(read_only=True)
    class_count = serializers.IntegerField(read_only=True)

    seed_categories = serializers.BooleanField(write_only=True, required=False, default=True)
    admin_full_name = serializers.CharField(write_only=True, required=False, allow_blank=True, max_length=255)
    admin_email = serializers.EmailField(write_only=True, required=False, allow_blank=True)
    admin_password = serializers.CharField(
        write_only=True, required=False, allow_blank=True, trim_whitespace=False,
        validators=[validate_password_length],
    )

    class Meta:
        model = Organization
        fields = [
            'id', 'name', 'slug', 'is_active', 'created_at',
            'user_count', 'student_count', 'book_count', 'class_count',
            'seed_categories', 'admin_full_name', 'admin_email', 'admin_password',
        ]
        read_only_fields = ['created_at']
        validators = []

    def _unique(self, field, value, message):
        taken = Organization.objects.filter(**{f'{field}__iexact': value})
        if self.instance is not None:
            taken = taken.exclude(pk=self.instance.pk)
        if taken.exists():
            raise serializers.ValidationError({field: message})

    def validate(self, attrs):
        name = attrs.get('name', getattr(self.instance, 'name', ''))
        if 'name' in attrs:
            self._unique('name', attrs['name'], "Une organisation porte déjà ce nom.")
        if 'slug' in attrs or self.instance is None:
            slug = slugify(attrs.get('slug') or name)[:60]
            if not slug:
                raise serializers.ValidationError({'slug': "Indiquez un code (lettres, chiffres, tirets)."})
            self._unique('slug', slug, "Ce code est déjà utilisé par une autre organisation.")
            attrs['slug'] = slug
        if self.instance is None and (attrs.get('admin_email') or attrs.get('admin_password')):
            if not attrs.get('admin_email') or not attrs.get('admin_password'):
                raise serializers.ValidationError({
                    'admin_email': "L'email et le mot de passe de l'administrateur vont ensemble.",
                })
        return attrs

    @transaction.atomic
    def create(self, validated_data):
        seed = validated_data.pop('seed_categories', True)
        admin_name = validated_data.pop('admin_full_name', '')
        admin_email = validated_data.pop('admin_email', '')
        admin_password = validated_data.pop('admin_password', '')
        organization = Organization.objects.create(**validated_data)
        if seed:
            for order, name in DEFAULT_CATEGORIES:
                Category.objects.create(organization=organization, name=name, order=order)
        if admin_email:
            User.objects.create_user(
                organization=organization,
                email=admin_email,
                username=admin_email.split('@')[0][:150] or 'admin',
                full_name=admin_name or None,
                password=admin_password,
                is_staff=True,
            )
        return organization

    def update(self, instance, validated_data):
        for key in ('seed_categories', 'admin_full_name', 'admin_email', 'admin_password'):
            validated_data.pop(key, None)
        return super().update(instance, validated_data)
