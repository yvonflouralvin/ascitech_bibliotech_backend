from django import forms
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.utils.html import format_html

from . import content
from organizations.models import Organization, default_organization

from .models import Book, BookPage, Category, Class, Student

User = get_user_model()


class OrganizationFieldMixin:
    """Champ organisation facultatif : laisse vide, l'objet rejoint
    l'organisation par defaut (Ascitech)."""

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'organization':
            kwargs['required'] = False
            kwargs['help_text'] = "Laisser vide pour l'organisation par défaut (Ascitech)."
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


@admin.register(Class)
class ClassAdmin(OrganizationFieldMixin, admin.ModelAdmin):
    list_display = ('name', 'organization', 'description', 'student_count')
    list_filter = ('organization',)
    search_fields = ('name',)

    @admin.display(description="Eleves")
    def student_count(self, obj):
        return obj.students.count()


@admin.register(Category)
class CategoryAdmin(OrganizationFieldMixin, admin.ModelAdmin):
    list_display = ('name', 'organization', 'order', 'book_count')
    list_filter = ('organization',)
    list_editable = ('order',)
    search_fields = ('name',)
    readonly_fields = ('slug',)
    fields = ('organization', 'name', 'description', 'order', 'slug')

    @admin.display(description="Livres classes")
    def book_count(self, obj):
        return obj.books.count()


@admin.register(BookPage)
class BookPageAdmin(admin.ModelAdmin):
    list_display = ('title', 'book', 'order')
    list_filter = ('book',)
    search_fields = ('title',)


class CoverImageInput(forms.ClearableFileInput):
    """Widget de la page de garde : fichier actuel affiche sans lien."""

    template_name = 'school/widgets/cover_image_input.html'

    def is_initial(self, value):
        return bool(value and getattr(value, 'name', None))


@admin.register(Book)
class BookAdmin(OrganizationFieldMixin, admin.ModelAdmin):
     # ✅ Colonnes affichées dans la liste
    list_display = (
        'title',
        'organization',
        'status_colored',
        'display_categories',
        'cover_source',
        'display_allowed_classes',
    )
    # `categories__isnull` permet de retrouver d'un clic les livres pas encore
    # classes, le cas le plus utile pendant la reprise du fonds existant.
    list_filter = ('organization', 'book_format', 'status', 'categories', ('categories', admin.EmptyFieldListFilter))
    search_fields = ('title', 'description')
    actions = ('action_clear_categories',)

    readonly_fields = (
        'slug',
        'page',
        'status',
        'processing_error',
        'created_at',
        'updated_at',
        'cover_preview',
    )

     # allowed_classes reste modifiable
    filter_horizontal = ('allowed_classes', 'categories')  # pratique pour ManyToManyField

    fieldsets = (
        ('Informations générales', {
            'fields': ('organization', 'title', 'author', 'description', 'book_format', 'book_file')
        }),
        ('Publication', {
            'fields': ('publish_state', 'publication_date')
        }),
        ('Statut de traitement', {
            'fields': ('status', 'processing_error')
        }),
        ('Classes autorisées', {
            'fields': ('allowed_classes',)  # ✅ Ici l'admin peut ajouter ou retirer des classes
        }),
        ('Catégories', {
            'fields': ('categories',),
            'description': (
                "Domaines thématiques du livre. Un ouvrage peut en couvrir "
                "plusieurs ; laisser vide place le livre uniquement dans "
                "« Tout le catalogue »."
            ),
        }),
        ('Couverture', {
            'fields': ('cover_image', 'cover_preview', 'cover_page'),
            'description': (
                "<strong>Page de garde</strong> : image affichée dans le catalogue. "
                "Elle est <strong>obligatoire pour un EPUB</strong> et facultative "
                "pour un PDF ; quand elle est fournie, elle remplace la page de "
                "couverture.<br>"
                "Sans page de garde, le catalogue utilise la page dont le numéro "
                "est indiqué ci-dessous. Mettre <strong>0</strong> pour afficher "
                "une couverture générée automatiquement (dégradé, titre et auteur)."
            ),
        }),
        ('Métadonnées (auto)', {
            'fields': ('slug', 'page', 'created_at', 'updated_at')
        }),
    )

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        if db_field.name == 'cover_image':
            kwargs['widget'] = CoverImageInput(attrs={'accept': 'image/jpeg,image/png,image/webp'})
        return super().formfield_for_dbfield(db_field, request, **kwargs)

    @admin.display(description="Couverture")
    def cover_source(self, obj):
        if obj.cover_image:
            return "page de garde"
        if obj.cover_page == 0:
            return "générée"
        return f"page {obj.cover_page}"

    @admin.display(description="Aperçu")
    def cover_preview(self, obj):
        # Les pages de garde n'ont pas d'URL publique : l'apercu est une
        # vignette integree a la page.
        path = content.cover_image_path(obj) if obj and obj.pk else None
        thumbnail = content.build_thumbnail(path, 160) if path else None
        if thumbnail is None:
            return format_html('<span style="color:gray;">aucune page de garde</span>')
        payload, mime = thumbnail
        return format_html(
            '<img src="data:{};base64,{}" alt="Page de garde" '
            'style="max-width:160px;border:1px solid #ddd;border-radius:4px;">',
            mime,
            payload,
        )

    # ✅ Affichage coloré et lisible du status
    def status_colored(self, obj):
        color_map = {
            'pending': 'gray',
            'processing': 'blue',
            'done': 'green',
            'error': 'red',
        }
        return format_html(
            '<span style="color:{}; font-weight:bold;">{}</span>',
            color_map.get(obj.status, 'black'),
            obj.get_status_display()
        )

    status_colored.short_description = "Statut"

    def get_queryset(self, request):
        # Deux colonnes de la liste parcourent des relations multiples :
        # sans prechargement, l'admin emet deux requetes par livre affiche.
        return super().get_queryset(request).prefetch_related('categories', 'allowed_classes')

    @admin.display(description="Catégories")
    def display_categories(self, obj):
        names = [c.name for c in obj.categories.all()]
        if not names:
            return format_html('<span style="color:gray;">non classé</span>')
        return ", ".join(names)

    @admin.action(description="Retirer toutes les catégories des livres sélectionnés")
    def action_clear_categories(self, request, queryset):
        for book in queryset:
            book.categories.clear()
        self.message_user(request, f"{queryset.count()} livre(s) declasse(s).")

    # ✅ Afficher les classes associées dans la liste
    def display_allowed_classes(self, obj):
        return ", ".join([c.name for c in obj.allowed_classes.all()])

    display_allowed_classes.short_description = "Classes autorisées"


class StudentAdminForm(forms.ModelForm):
    """Creation d'un eleve et de son compte utilisateur en un seul formulaire.

    A la creation, le mot de passe est obligatoire. En modification il reste
    facultatif : le laisser vide conserve le mot de passe existant.
    """

    username = forms.CharField(
        required=True,
        help_text="Nom d'utilisateur du compte eleve.",
    )
    email = forms.EmailField(
        required=True,
        help_text="Sert d'identifiant de connexion.",
    )
    password = forms.CharField(
        label='Mot de passe',
        widget=forms.PasswordInput(render_value=False),
        required=False,
        help_text="Laisser vide pour conserver le mot de passe actuel.",
    )

    organization = forms.ModelChoiceField(
        label='Organisation',
        queryset=Organization.objects.all(),
        help_text="L'email et le nom d'utilisateur sont uniques dans l'organisation.",
    )

    class Meta:
        model = Student
        fields = ['full_name', 'school_class']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        user = getattr(self.instance, 'user', None)
        if user is not None and user.pk:
            self.fields['organization'].initial = user.organization_id
            self.fields['username'].initial = user.username
            self.fields['email'].initial = user.email
        else:
            self.fields['organization'].initial = default_organization()
            # Creation : le mot de passe devient obligatoire.
            self.fields['password'].required = True
            self.fields['password'].help_text = "Mot de passe initial du compte eleve."

    def _existing_user(self):
        user = getattr(self.instance, 'user', None)
        return user if user is not None and user.pk else None

    def clean(self):
        cleaned = super().clean()
        organization = cleaned.get('organization')
        if organization is None:
            return cleaned
        current = self._existing_user()
        for field, message in (
            ('email', "Cet email est deja utilise par un autre compte de l'organisation."),
            ('username', "Ce nom d'utilisateur est deja pris dans l'organisation."),
        ):
            value = cleaned.get(field)
            if not value:
                continue
            taken = User.objects.filter(organization=organization, **{f'{field}__iexact': value})
            if current is not None:
                taken = taken.exclude(pk=current.pk)
            if taken.exists():
                self.add_error(field, message)
        school_class = cleaned.get('school_class')
        if school_class is not None and school_class.organization_id != organization.pk:
            self.add_error('school_class', "Cette classe appartient a une autre organisation.")
        return cleaned

    def save(self, commit=True):
        username = self.cleaned_data['username']
        email = self.cleaned_data['email']
        password = self.cleaned_data.get('password')
        full_name = self.cleaned_data.get('full_name')

        user = self._existing_user()
        if user is None:
            # create_user hache le mot de passe ; ne jamais passer par
            # User.objects.create() qui l'enregistrerait en clair.
            user = User.objects.create_user(
                organization=self.cleaned_data['organization'],
                username=username,
                email=email,
                password=password,
                full_name=full_name,
            )
        else:
            user.organization = self.cleaned_data['organization']
            user.username = username
            user.email = email
            user.full_name = full_name
            if password:
                user.set_password(password)
            user.save()

        student = super().save(commit=False)
        student.user = user
        if commit:
            student.save()
            self.save_m2m()
        return student


@admin.register(Student)
class StudentAdmin(admin.ModelAdmin):
    form = StudentAdminForm
    list_display = ('full_name', 'user', 'school_class')
    list_filter = ('user__organization', 'school_class')
    search_fields = ('full_name', 'user__email', 'user__username')
