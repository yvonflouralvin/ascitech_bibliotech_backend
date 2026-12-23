from rest_framework.permissions import BasePermission


def is_admin(user) -> bool:
    """Compte autorise a utiliser l'administration : `is_staff` ou superutilisateur."""
    return bool(
        user
        and user.is_authenticated
        and user.is_active
        and (user.is_staff or user.is_superuser)
    )


class IsAdminAccount(BasePermission):
    message = "Ce compte n'a pas acces a l'administration."

    def has_permission(self, request, view):
        return is_admin(request.user)


class IsSuperuser(BasePermission):
    message = "Réservé aux super-administrateurs."

    def has_permission(self, request, view):
        return is_admin(request.user) and request.user.is_superuser
