from django.urls import path
from rest_framework.routers import DefaultRouter
from .views import RiskViewSet, RiskLogViewSet, ExportLogView, RiskConfigView, RiskExcelTemplateView, RiskExcelImportView

router = DefaultRouter()
router.register('logs', RiskLogViewSet, basename='risk-log')
router.register('view-log', RiskLogViewSet, basename='view-log')

router.register('', RiskViewSet, basename='risk')

urlpatterns = [
    path('export-log/', ExportLogView.as_view(), name='export-log'),
    path('config/', RiskConfigView.as_view(), name='risk-config'),
    path('template/', RiskExcelTemplateView.as_view(), name='risk-excel-template'),
    path('import/', RiskExcelImportView.as_view(), name='risk-excel-import'),
] + router.urls