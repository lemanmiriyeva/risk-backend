from django.urls import path
from rest_framework.routers import DefaultRouter

from .views import CalendarEntryViewSet, CalendarMonthView, FeedView

app_name = 'agenda'

router = DefaultRouter()
router.register('entries', CalendarEntryViewSet, basename='calendar-entry')

urlpatterns = [
    path('calendar/', CalendarMonthView.as_view(), name='calendar'),
    path('feed/', FeedView.as_view(), name='feed'),
] + router.urls
