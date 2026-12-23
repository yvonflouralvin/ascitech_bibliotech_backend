from django.urls import path

from .views import LogoutView, ProfileView

urlpatterns = [
    path('me/', ProfileView.as_view(), name='user-profile'),
    path('logout/', LogoutView.as_view(), name='logout'),
]
