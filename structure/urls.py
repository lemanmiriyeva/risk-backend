from django.urls import path

from .views import StructureView

app_name = 'structure'

urlpatterns = [
    path('', StructureView.as_view(), name='structure'),
]
