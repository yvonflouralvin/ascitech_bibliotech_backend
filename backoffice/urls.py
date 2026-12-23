from django.urls import path
from rest_framework.routers import SimpleRouter

from . import views

router = SimpleRouter()
router.register('books', views.BookViewSet, basename='admin-book')
router.register('classes', views.ClassViewSet, basename='admin-class')
router.register('categories', views.CategoryViewSet, basename='admin-category')
router.register('students', views.StudentViewSet, basename='admin-student')
router.register('users', views.UserViewSet, basename='admin-user')
router.register('organizations', views.OrganizationViewSet, basename='admin-organization')

urlpatterns = [
    path('me/', views.MeView.as_view(), name='admin-me'),
    path('stats/', views.StatsView.as_view(), name='admin-stats'),
    path('activity/live/', views.ActivityLiveView.as_view(), name='admin-activity-live'),
    path('activity/summary/', views.ActivitySummaryView.as_view(), name='admin-activity-summary'),
    path('activity/overview/', views.ActivityOverviewView.as_view(), name='admin-activity-overview'),
    *router.urls,
]
