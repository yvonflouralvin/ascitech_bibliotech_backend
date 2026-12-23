from rest_framework import serializers
from django.contrib.auth import get_user_model

User = get_user_model()

class UserSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ['id', 'email', 'username', 'full_name']
        # Email et identifiant sont geres par l'administration de l'organisation
        # (unicite par organisation) : un eleve ne peut pas les modifier.
        read_only_fields = ['id', 'email', 'username']
