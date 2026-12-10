import logging
from django.conf import settings
from rest_framework import viewsets, filters
from rest_framework.views import APIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework import status
from django_filters.rest_framework import DjangoFilterBackend

from django.http import HttpResponse
from rest_framework.parsers import FormParser, MultiPartParser

from core.permissions import ModuleAccessPermission
from core.mixins import OrganizationScopedMixin
from .models import Risk, RiskLog
from .serializers import RiskSerializer, RiskLogSerializer
from .filters import RiskFilterSet, RiskLogFilterSet
from . import services

logger = logging.getLogger('colored')


class ExportLogView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        export_type = request.data.get('export_type', 'unknown')
        row_count = request.data.get('row_count', 0)
        filters_applied = request.data.get('filters', {})
        user = request.user

        logger.info(
            f"Excel ixracı - {user.username} '{export_type}' cədvəlini ixrac etdi "
            f"({row_count} sətir, filtrlər={filters_applied})"
        )

        try:
            services.log_exported(
                user=user,
                export_type=export_type,
                row_count=row_count,
                filters=filters_applied,
                request=request,
            )
            return Response(status=status.HTTP_201_CREATED)
        except Exception as e:
            logger.error(f"ExportLogView - xəta ({user.username}): {str(e)}")
            return Response({'detail': 'Export logu saxlanılmadı'}, status=status.HTTP_400_BAD_REQUEST)


class RiskConfigView(APIView):
    """Frontend üçün funksiya bayraqları (məs. gizli saxlanılan "Beynəlxalq çərçivə istinadı")."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response({
            'show_international_framework': bool(getattr(settings, 'RISK_SHOW_INTERNATIONAL_FRAMEWORK', False)),
        })


class RiskExcelMixin:
    """Risk səhifəsindən Excel şablonu (yüklə) və doldurulmuş faylın yüklənməsi.
    Risk vərəqləri risk cədvəlinə düşür; RCSA vərəqi (nəzarətlər, əlaqələr) də varsa və istifadəçi RCSA kataloqunu
    idarə edə bilirsə, o da RCSA-ya əlavə olunur."""
    permission_classes = [ModuleAccessPermission]
    module_code = "risk"
    sub_module_code = "risk_register"

    def _org(self, request):
        if not request.user.organization_id:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied('İstifadəçinin qurumu təyin edilməyib.')
        return request.user.organization_id


class RiskExcelTemplateView(RiskExcelMixin, APIView):
    def get(self, request):
        from rcsa import excel
        from rcsa.permissions import can_manage_catalog
        scope = 'all' if can_manage_catalog(request.user) else 'risks'
        content = excel.build_template(self._org(request), prefill=request.query_params.get('prefill') in ('1', 'true'), scope=scope)
        resp = HttpResponse(content, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        resp['Content-Disposition'] = 'attachment; filename="Risk-sablon.xlsx"'
        resp['X-Content-Type-Options'] = 'nosniff'
        return resp


class RiskExcelImportView(RiskExcelMixin, APIView):
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        from rcsa import excel
        from rcsa.permissions import can_manage_catalog
        self._org(request)
        # RCSA vərəqi (nəzarətlər, əlaqələr) varsa o da RCSA-ya əlavə olunur - yalnız kataloq idarəçisi üçün;
        # digər istifadəçilərdə yalnız risk vərəqləri işlənir.
        scope = 'all' if can_manage_catalog(request.user) else 'risks'
        dry_run = str(request.data.get('dry_run', '1')).lower() not in ('0', 'false', 'no')
        try:
            summary = excel.import_workbook(request.user, request.FILES.get('file'), dry_run=dry_run, scope=scope)
        except excel.ImportErrors as exc:
            return Response({'ok': False, 'dry_run': dry_run, 'errors': exc.args[0]}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'ok': True, 'dry_run': dry_run, 'summary': summary, 'errors': []})


class RiskViewSet(OrganizationScopedMixin, viewsets.ModelViewSet):
    queryset = Risk.objects.select_related('created_by', 'updated_by', 'organization').all()
    serializer_class = RiskSerializer
    permission_classes = [ModuleAccessPermission]
    module_code = "risk"

    action_sub_module_codes = {
        "list": ["risk_register", "risk_view_table"],
        "retrieve": ["risk_register", "risk_view_table"],
        "create": ["risk_register"],
        "update": ["risk_register"],
        "partial_update": ["risk_register"],
        "destroy": ["risk_register"],
    }

    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_class = RiskFilterSet
    ordering_fields = ['risk_degree', 'created_at', 'updated_at', 'designation']
    ordering = ['-created_at']

    @property
    def search_fields(self):
        fields = ['designation', 'legal_basis', 'standard_references']
        if getattr(settings, 'RISK_SHOW_INTERNATIONAL_FRAMEWORK', False):
            fields.append('international_framework')
        return fields

    def list(self, request, *args, **kwargs):
        response = super().list(request, *args, **kwargs)
        try:
            if isinstance(response.data, dict) and 'results' in response.data:
                row_count = len(response.data['results'])
            else:
                row_count = len(response.data)
            services.log_viewed_list(
                user=request.user,
                row_count=row_count,
                filters=request.query_params.dict(),
                request=request,
            )
        except Exception as e:
            logger.error(f"RiskViewSet.list - baxış loqu yazıla bilmədi: {str(e)}")
        return response

    def retrieve(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance)
        try:
            services.log_viewed_detail(instance, request.user, request=request)
        except Exception as e:
            logger.error(f"RiskViewSet.retrieve - baxış loqu yazıla bilmədi: {str(e)}")
        return Response(serializer.data)

    def update(self, request, *args, **kwargs):
        logger.info(
            f"RiskViewSet.update çağırıldı - method={request.method}, "
            f"user={request.user}, pk={kwargs.get('pk')}, data={request.data}"
        )
        try:
            response = super().update(request, *args, **kwargs)
            logger.info(f"RiskViewSet.update nəticəsi - status={response.status_code}")
            return response
        except Exception as e:
            logger.error(f"RiskViewSet.update - xəta: {str(e)}")
            raise

    def partial_update(self, request, *args, **kwargs):
        logger.info(
            f"RiskViewSet.partial_update çağırıldı - method={request.method}, "
            f"user={request.user}, pk={kwargs.get('pk')}, data={request.data}"
        )
        try:
            response = super().partial_update(request, *args, **kwargs)
            logger.info(f"RiskViewSet.partial_update nəticəsi - status={response.status_code}")
            return response
        except Exception as e:
            logger.error(f"RiskViewSet.partial_update - xəta: {str(e)}")
            raise

    def perform_create(self, serializer):
        user = self.request.user
        org_id = getattr(user, "organization_id", None)

        if not org_id and not user.is_superuser:
            logger.error(f"RiskViewSet.perform_create - {user.username} üçün organization təyin edilməyib")
            raise Exception("İstifadəçinin qurumu təyin edilməyib.")

        try:
            instance = serializer.save(
                created_by=user,
                updated_by=user,
                organization=user.organization if org_id else None,
            )
            services.log_created(instance, user, request=self.request)
            logger.info(f"RiskViewSet - {user.username} yeni risk yaratdı (id={instance.id})")
        except Exception as e:
            logger.error(f"RiskViewSet.perform_create - xəta ({user.username}): {str(e)}")
            raise

    def perform_update(self, serializer):
        from types import SimpleNamespace
        user = self.request.user
        try:
            old_values = {f: getattr(serializer.instance, f) for f in services.TRACKED_FIELDS}
            updated = serializer.save(updated_by=user)
            services.log_updated(SimpleNamespace(**old_values), updated, user, request=self.request)
            logger.info(f"RiskViewSet - {user.username} riski yenilədi (id={updated.id})")
        except Exception as e:
            logger.error(f"RiskViewSet.perform_update - xəta ({user.username}): {str(e)}")
            raise

    def perform_destroy(self, instance):
        user = self.request.user
        try:
            services.log_deleted(instance, user, request=self.request)
            risk_id = instance.id
            instance.delete()
            logger.info(f"RiskViewSet - {user.username} riski sildi (id={risk_id})")
        except Exception as e:
            logger.error(f"RiskViewSet.perform_destroy - xəta ({user.username}): {str(e)}")
            raise


class RiskLogViewSet(OrganizationScopedMixin, viewsets.ReadOnlyModelViewSet):
    queryset = RiskLog.objects.select_related('user', 'risk', 'organization').all()
    serializer_class = RiskLogSerializer
    permission_classes = [ModuleAccessPermission]
    module_code = "risk"
    sub_module_code = "risk_log"

    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_class = RiskLogFilterSet
    search_fields = ['risk_designation', 'user_username_snapshot']
    ordering_fields = ['timestamp']
    ordering = ['-timestamp']