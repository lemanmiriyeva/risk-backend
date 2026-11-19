import calendar as pycal
import datetime

from django.db.models import Q
from django.db.models.functions import ExtractDay, ExtractMonth
from django.utils import timezone
from rest_framework import viewsets
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from authentication.models import User
from bulletin.models import Circular, NewsPost
from .models import CalendarEntry
from .permissions import CalendarAdminPermission, can_manage_calendar
from .serializers import CalendarEntrySerializer


def _org_q(user, field='organization'):
    if user.is_superuser:
        return Q()
    return Q(**{f'{field}_id': getattr(user, 'organization_id', None)}) | Q(**{f'{field}__isnull': True})


def _year_month(request):
    today = timezone.localdate()
    try:
        year = int(request.query_params.get('year', today.year))
        month = int(request.query_params.get('month', today.month))
        datetime.date(year, month, 1)
    except (TypeError, ValueError):
        raise ValidationError('year/month yanlışdır.')
    return year, month


class CalendarEntryViewSet(viewsets.ModelViewSet):
    """Təqvim admini üçün bayram/hüzn/əlamətdar gün qeydləri."""

    serializer_class = CalendarEntrySerializer
    permission_classes = [CalendarAdminPermission]

    def get_queryset(self):
        qs = CalendarEntry.objects.filter(_org_q(self.request.user))
        year = self.request.query_params.get('year')
        month = self.request.query_params.get('month')
        if year:
            qs = qs.filter(date__year=year)
        if month:
            qs = qs.filter(date__month=month)
        return qs

    def perform_create(self, serializer):
        user = self.request.user
        org = serializer.validated_data.get('organization')
        if not user.is_superuser and org is not None and org.id != getattr(user, 'organization_id', None):
            org = user.organization
        serializer.save(created_by=user, organization=org)


class CalendarMonthView(APIView):
    """Ay üzrə: bayram/hüzn/əlamətdar günlər + əməkdaşların ad günləri (hər kəs üçün)."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        year, month = _year_month(request)
        user = request.user

        entries = CalendarEntry.objects.filter(_org_q(user), date__year=year, date__month=month)

        users = User.objects.filter(is_active=True, birth_date__isnull=False)
        if not user.is_superuser:
            org_id = getattr(user, 'organization_id', None)
            users = users.filter(organization_id=org_id) if org_id else users.none()
        users = (users.annotate(bm=ExtractMonth('birth_date'), bd=ExtractDay('birth_date'))
                 .filter(bm=month).order_by('bd', 'firstname', 'lastname'))

        last_day = pycal.monthrange(year, month)[1]
        birthdays = []
        for u in users:
            if u.birth_date.day > last_day:  # 29 fevral qeyri-kəbisə ilində
                continue
            birthdays.append({
                'id': u.id,
                'name': ' '.join(p for p in [u.firstname, u.lastname] if p) or u.username,
                'date': datetime.date(year, month, u.birth_date.day).isoformat(),
            })

        return Response({
            'year': year,
            'month': month,
            'today': timezone.localdate().isoformat(),
            'entries': CalendarEntrySerializer(entries, many=True).data,
            'birthdays': birthdays,
            'can_manage': can_manage_calendar(user),
        })


class FeedView(APIView):
    """Ana səhifədəki "Elanlar": xəbərlər/elanlar və sənədlər, hər biri növ teqi ilə."""

    permission_classes = [IsAuthenticated]
    LIMIT = 15

    def get(self, request):
        user = request.user
        news = (NewsPost.objects.filter(is_active=True).filter(_org_q(user))
                .order_by('-published_at')[: self.LIMIT])
        circulars = (Circular.objects.select_related('category').filter(is_active=True)
                     .filter(_org_q(user)).order_by('-document_date', '-created_at')[: self.LIMIT])

        items = []
        for n in news:
            items.append({
                'id': f'news-{n.id}', 'type': n.post_type, 'type_label': n.get_post_type_display(),
                'title': n.title, 'summary': n.summary, 'date': n.published_at.isoformat(),
                'link': '/elanlar/xeberler',
            })
        for c in circulars:
            date = c.document_date or c.created_at.date()
            items.append({
                'id': f'doc-{c.id}', 'type': c.category.key, 'type_label': c.category.label,
                'title': c.title, 'summary': c.number or '', 'date': date.isoformat(),
                'link': f'/elanlar/senedler?category={c.category.key}',
            })
        items.sort(key=lambda i: i['date'], reverse=True)
        return Response(items[: self.LIMIT])
