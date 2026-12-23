from django.contrib.auth.models import AbstractUser, UserManager
from django.db import models

from organizations.models import OrganizationOwned


class User(OrganizationOwned, AbstractUser):
    """Compte de connexion, rattache a une organisation.

    L'email et le nom d'utilisateur sont uniques **par organisation** : deux
    etablissements peuvent avoir chacun un « amani@gmail.com ». La connexion
    passe donc par `users.backends.OrganizationEmailBackend`, qui accepte un
    code d'organisation facultatif.
    """

    organization = models.ForeignKey(
        'organizations.Organization', on_delete=models.PROTECT, related_name='users',
        verbose_name="Organisation",
    )
    email = models.EmailField()
    username = models.CharField(max_length=150)
    full_name = models.CharField(max_length=255, blank=True, null=True)

    objects = UserManager()

    USERNAME_FIELD = 'email'
    REQUIRED_FIELDS = ['username']

    def __str__(self):
        return self.email

    class Meta:
        verbose_name = "Utilisateur"
        verbose_name_plural = "Utilisateurs"
        constraints = [
            models.UniqueConstraint(fields=['organization', 'email'], name='user_email_per_organization'),
            models.UniqueConstraint(fields=['organization', 'username'], name='user_username_per_organization'),
        ]
