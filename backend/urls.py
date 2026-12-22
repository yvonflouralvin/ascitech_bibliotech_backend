"""
URL configuration for backend project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import path, include
from rest_framework_simplejwt.views import (
    TokenObtainPairView,
    TokenRefreshView,
)

from django.conf import settings
from django.conf.urls.static import static

# L'administration Django reste en secours, reservee aux superutilisateurs :
# le travail courant se fait dans l'administration Next.js.
admin.site.has_permission = lambda request: request.user.is_active and request.user.is_superuser
admin.site.site_header = "Bibliotech — administration de secours"

urlpatterns = [
    path('admin/', admin.site.urls),
    path('api/apps/auth/', TokenObtainPairView.as_view(), name='token_obtain_pair'),
    path('api/apps/auth/token/refresh/', TokenRefreshView.as_view(), name='token_refresh'),


    # Users endpoints
    path('api/apps/users/', include('users.urls')),

    # Administration (application Next.js), reservee aux comptes is_staff.
    path('api/apps/admin/', include('backoffice.urls')),
    # Mesure d'usage envoyee par les applications (sessions de lecture).
    path('api/apps/activity/', include('activity.urls')),

    path('api/apps/', include('school.urls')),
]

if settings.DEBUG:
    urlpatterns += static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)