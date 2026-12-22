from django.apps import AppConfig


class ActivityConfig(AppConfig):
    """Mesure de l'usage des applications : temps passe, lectures, presence.

    Les applications (Flutter, web) envoient des sessions ; l'administration
    en tire les statistiques (`backoffice`).
    """

    default_auto_field = 'django.db.models.BigAutoField'
    name = 'activity'
    verbose_name = "Activité de lecture"
