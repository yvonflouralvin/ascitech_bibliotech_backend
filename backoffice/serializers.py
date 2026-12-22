"""Serializers de l'administration.

Champs toujours enumeres explicitement (voir CLAUDE.md : jamais `__all__`).
"""

import os

from django.contrib.auth import get_user_model
from django.db import transaction
from django.core.validators import FileExtensionValidator
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.validators import UniqueValidator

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
        extra_kwargs = {
            'name': {'validators': [UniqueValidator(Class.objects.all(), "Une classe porte déjà ce nom.", lookup='iexact')]},
        }


class CategorySerializer(serializers.ModelSerializer):
    book_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Category
        fields = ['id', 'name', 'slug', 'description', 'order', 'book_count']
        read_only_fields = ['slug']
        extra_kwargs = {
            'name': {'validators': [UniqueValidator(Category.objects.all(), "Un domaine porte déjà ce nom.", lookup='iexact')]},
        }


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

    def _check_unique(self, field, value, message):
        taken = User.objects.filter(**{f'{field}__iexact': value})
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

    def validate_email(self, value):
        taken = User.objects.filter(email__iexact=value)
        if self.instance is not None:
            taken = taken.exclude(pk=self.instance.pk)
        if taken.exists():
            raise serializers.ValidationError("Cet email est déjà utilisé par un autre compte.")
        return value

    def validate_username(self, value):
        taken = User.objects.filter(username__iexact=value)
        if self.instance is not None:
            taken = taken.exclude(pk=self.instance.pk)
        if taken.exists():
            raise serializers.ValidationError("Ce nom d'utilisateur est déjà pris.")
        return value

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
        return User.objects.create_user(password=password, **validated_data)

    def update(self, instance, validated_data):
        password = validated_data.pop('password', '')
        user = super().update(instance, validated_data)
        if password:
            user.set_password(password)
            user.save(update_fields=['password'])
        return user


class MeSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ['id', 'email', 'username', 'full_name', 'is_staff', 'is_superuser']
        read_only_fields = fields
