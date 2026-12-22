from django.urls import path

from .ingest import ActivityIngestView

urlpatterns = [
    path('', ActivityIngestView.as_view(), name='activity-ingest'),
]
