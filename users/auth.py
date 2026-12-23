"""Connexion par email + mot de passe, avec code d'organisation facultatif.

L'email n'est unique que dans une organisation. Pour ne pas imposer le code
aux applications deja installees, il n'est demande que s'il est vraiment
necessaire : si un seul compte correspond au couple email + mot de passe, la
connexion aboutit. Le code n'est exige (400 `organization_required`) que si
plusieurs organisations ont un compte avec cet email **et** ce mot de passe.
Une adresse inconnue ou un mauvais mot de passe donnent toujours le meme 401 :
on ne revele pas qu'un email existe.
"""

from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend
from django.contrib.auth.models import update_last_login
from rest_framework import exceptions, serializers
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
from rest_framework_simplejwt.settings import api_settings

User = get_user_model()

ORGANIZATION_REQUIRED = 'organization_required'


def find_login_users(email, password, organization=None):
    """Comptes actifs (organisation active) dont l'email et le mot de passe correspondent."""
    if not email or password is None:
        return []
    users = User.objects.filter(
        email__iexact=email.strip(), is_active=True, organization__is_active=True,
    ).select_related('organization')
    if organization:
        users = users.filter(organization__slug__iexact=organization.strip())
    candidates = list(users)
    if not candidates:
        # Meme cout qu'une verification reelle : le temps de reponse ne
        # trahit pas l'existence de l'adresse.
        User().set_password(password)
        return []
    return [user for user in candidates if user.check_password(password)]


class OrganizationEmailBackend(ModelBackend):
    """Backend Django (admin de secours, `authenticate()`).

    L'admin Django passe l'email dans `username`. Sans code, une connexion
    ambigue echoue : l'admin de secours n'a pas de champ organisation.
    """

    def authenticate(self, request, email=None, password=None, organization=None, username=None, **kwargs):
        matches = find_login_users(email or username, password, organization)
        if len(matches) == 1 and self.user_can_authenticate(matches[0]):
            return matches[0]
        return None


class OrganizationRequired(exceptions.APIException):
    status_code = 400
    default_code = ORGANIZATION_REQUIRED


class OrganizationTokenObtainSerializer(TokenObtainPairSerializer):
    """`POST /api/apps/auth/` : `{email, password, organization?}`."""

    default_error_messages = {
        'no_active_account': "Email ou mot de passe incorrect.",
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['organization'] = serializers.CharField(required=False, allow_blank=True, max_length=60)

    def validate(self, attrs):
        matches = find_login_users(attrs.get('email'), attrs.get('password'), attrs.get('organization') or None)
        if len(matches) > 1:
            raise OrganizationRequired({
                'code': ORGANIZATION_REQUIRED,
                'detail': "Cette adresse est utilisée dans plusieurs établissements : "
                          "indiquez le code de votre établissement.",
            })
        if not matches:
            raise exceptions.AuthenticationFailed(self.error_messages['no_active_account'], 'no_active_account')

        self.user = matches[0]
        refresh = self.get_token(self.user)
        if api_settings.UPDATE_LAST_LOGIN:
            update_last_login(None, self.user)
        return {'refresh': str(refresh), 'access': str(refresh.access_token)}


class OrganizationJWTAuthentication(JWTAuthentication):
    """Refuse les jetons d'un compte dont l'organisation a ete desactivee."""

    def get_user(self, validated_token):
        user = super().get_user(validated_token)
        if not user.organization.is_active:
            raise exceptions.AuthenticationFailed("Cet établissement est désactivé.", code='organization_inactive')
        return user
