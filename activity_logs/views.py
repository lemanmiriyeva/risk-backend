import logging
from rest_framework import viewsets, filters
from django_filters.rest_framework import DjangoFilterBackend

from core.permissions import ModuleAccessPermission, IsSuperUserOnly
from .models import ActivityLog
from .serializers import ActivityLogSerializer
from .filters import ActivityLogFilterSet

logger = logging.getLogger('colored')


class ActivityLogViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = ActivityLog.objects.select_related('user', 'user__organization').all()
    serializer_class = ActivityLogSerializer
    # Hamının hərəkətləri göründüyü üçün yalnız baş admin (superuser) üçündür.
    permission_classes = [IsSuperUserOnly, ModuleAccessPermission]
    module_code = "activity_logs"

    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_class = ActivityLogFilterSet
    search_fields = ['user_username_snapshot', 'description', 'request_path', 'module_title']
    ordering_fields = ['timestamp']
    ordering = ['-timestamp']

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user

        if not user or not user.is_authenticated:
            return qs.none()
        if user.is_superuser:
            return qs
        if getattr(user, "is_org_admin", False) and getattr(user, "organization_id", None):
            return qs.filter(user__organization_id=user.organization_id)
        return qs.filter(user=user)