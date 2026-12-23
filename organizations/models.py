"""Organisations : chaque etablissement a ses livres, classes, domaines et comptes.

Les donnees d'une organisation ne sont jamais visibles depuis une autre. Seuls
les super-administrateurs voient toutes les organisations.
"""

from django.db import models

#: Organisation historique : toutes les donnees anterieures lui sont rattachees.
DEFAULT_ORGANIZATION_SLUG = 'ascitech'
DEFAULT_ORGANIZATION_NAME = 'Ascitech'

#: Domaines proposes a une nouvelle organisation (copies, puis administrables).
DEFAULT_CATEGORIES = [
    (10, 'Sciences et Mathématiques'),
    (20, 'Informatique, Technologie et Robotique'),
    (30, 'Langues et Littérature'),
    (40, 'Sciences humaines et sociales'),
    (50, 'Économie, Gestion et Entrepreneuriat'),
    (60, 'Arts et Culture'),
    (70, 'Développement personnel et Orientation'),
    (80, 'Religion et Spiritualité'),
    (90, 'Encyclopédies et Ouvrages de référence'),
]


class Organization(models.Model):
    name = models.CharField("Nom", max_length=150, unique=True)
    # Code saisi a la connexion lorsqu'un email existe dans plusieurs
    # organisations : court, en minuscules, sans espace.
    slug = models.SlugField("Code", max_length=60, unique=True)
    is_active = models.BooleanField("Active", default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']
        verbose_name = "Organisation"
        verbose_name_plural = "Organisations"

    def __str__(self):
        return self.name


def default_organization():
    """Identifiant de l'organisation par defaut (creee au besoin)."""
    organization, _ = Organization.objects.get_or_create(
        slug=DEFAULT_ORGANIZATION_SLUG, defaults={'name': DEFAULT_ORGANIZATION_NAME}
    )
    return organization.pk


class OrganizationOwned:
    """A placer avant `models.Model` : un objet enregistre sans organisation
    rejoint l'organisation par defaut.

    Sert aux commandes (`createsuperuser`), a l'admin Django de secours et aux
    tests ; les vues de l'administration fixent toujours l'organisation. Ce
    n'est volontairement pas un `default=` de champ : Django instancie le
    modele utilisateur lors de ses verifications, avant meme `migrate`, et un
    defaut qui interroge la base casserait toutes les commandes.
    """

    def save(self, *args, **kwargs):
        if self.organization_id is None:
            self.organization_id = default_organization()
        super().save(*args, **kwargs)
