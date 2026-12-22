from django.apps import AppConfig


class BackofficeConfig(AppConfig):
    """API de l'administration (application Next.js `ascitech_bibliotech_admin`).

    Aucun modele propre : l'application expose les modeles de `school` et
    `users` aux comptes administrateur, sous `/api/apps/admin/`.
    """

    default_auto_field = 'django.db.models.BigAutoField'
    name = 'backoffice'
    verbose_name = "Administration (API)"
