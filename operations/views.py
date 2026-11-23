import logging

from django.db.models import F, Q
from django.shortcuts import get_object_or_404
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import filters, viewsets
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.status import HTTP_200_OK, HTTP_400_BAD_REQUEST, HTTP_403_FORBIDDEN
from rest_framework.views import APIView
from rest_framework_simplejwt.authentication import JWTAuthentication

from core.permissions import ModuleAccessPermission

from .filters import OperationFilterSet
from .models import Operation
from .serializers import OperationReviewSerializer, OperationSerializer
from .services import advance_approval_step

logger = logging.getLogger('colored')


class OperationViewSet(viewsets.ReadOnlyModelViewSet):
    """Mərkəzi 'Əməliyyatlar' siyahısı - CRUD loqları + təsdiq tələb edən əməliyyatlar."""

    queryset = Operation.objects.select_related(
        'user', 'organization', 'module', 'content_type'
    ).prefetch_related('approval_steps').all()
    serializer_class = OperationSerializer
    permission_classes = [ModuleAccessPermission]
    module_code = "operations"

    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_class = OperationFilterSet
    search_fields = ['user_username_snapshot', 'description', 'object_repr', 'category_title']
    ordering_fields = ['created_at']
    ordering = ['-created_at']

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user

        if not user or not user.is_authenticated:
            return qs.none()
        # Hamı (superuser və qurum admini də) yalnız ÖZ əməliyyatlarını görür. Başqalarının
        # hərəkətləri "Hərəkət tarixçəsi"ndədir və yalnız baş admin üçün açıqdır.
        # Təsdiqləyici isə özünə təyin olunmuş əməliyyatı ("Daxil olanlar") də görə bilər.
        if self.action == 'list' and self.request.query_params.get('scope') != 'incoming':
            return qs.filter(user=user)
        if self.request.query_params.get('scope') == 'incoming':
            return self._incoming(qs, user)
        return qs.filter(Q(user=user) | Q(approval_steps__approver=user)).distinct()

    @staticmethod
    def _incoming(qs, user):
        """Cari mərhələsi məndən təsdiq gözləyən əməliyyatlar."""
        return qs.filter(
            operation_type=Operation.TYPE_APPROVAL,
            status__in=(Operation.STATUS_PENDING, Operation.STATUS_IN_PROGRESS),
            approval_steps__step_number=F('current_step'),
            approval_steps__approver=user,
            approval_steps__status='pending',
        ).distinct()


class OperationReviewView(APIView):
    """Cari mərhələnin təsdiqləyicisi (və ya superuser) tərəfindən təsdiq/rədd."""

    permission_classes = [IsAuthenticated]
    authentication_classes = (JWTAuthentication,)

    def patch(self, request, id):
        user = request.user
        operation = get_object_or_404(Operation, id=id)

        if operation.operation_type != Operation.TYPE_APPROVAL:
            return Response(
                {"detail": "Bu əməliyyat təsdiq tələb etmir."}, status=HTTP_400_BAD_REQUEST
            )
        if operation.status not in (Operation.STATUS_PENDING, Operation.STATUS_IN_PROGRESS):
            return Response(
                {"detail": "Bu əməliyyat artıq yekunlaşıb."}, status=HTTP_400_BAD_REQUEST
            )

        step = operation.approval_steps.filter(step_number=operation.current_step).first()
        if not step:
            return Response({"detail": "Aktiv mərhələ tapılmadı."}, status=HTTP_400_BAD_REQUEST)
        if not user.is_superuser and step.approver_id and step.approver_id != user.id:
            return Response({"detail": "Bu mərhələni təsdiqləmək icazəniz yoxdur."}, status=HTTP_403_FORBIDDEN)

        serializer = OperationReviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        operation = advance_approval_step(
            operation=operation,
            reviewer=user,
            action=serializer.validated_data["action"],
            comment=serializer.validated_data.get("comment", ""),
        )

        logger.info(
            f"OperationReviewView.patch - {user.username} əməliyyat #{operation.id} üçün "
            f"{serializer.validated_data['action']} qərarı verdi"
        )

        out = OperationSerializer(operation, context={"request": request})
        return Response(out.data, status=HTTP_200_OK)