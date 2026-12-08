import datetime as dt

from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from . import excel, services
from .models import MealResponse, MenuComment, MenuDay, MenuItem, cutoff_hour
from .permissions import MEALS_MODULE_CODE, MealsPermission, is_department_head, is_menu_admin


def parse_date(value, field='date'):
    try:
        return dt.date.fromisoformat(str(value))
    except (TypeError, ValueError):
        raise ValidationError({field: ['Tarix YYYY-AA-GG formatında olmalıdır.']})


def item_dict(i):
    return {
        'id': i.id, 'category': i.category, 'category_display': i.get_category_display(), 'name': i.name,
        'calories': i.calories, 'is_vegetarian': i.is_vegetarian, 'allergens': i.allergens,
    }


def comment_dict(c, user):
    return {
        'id': c.id, 'body': c.body, 'created_at': c.created_at,
        'author': {'id': c.author_id, 'full_name': services.full_name(c.author)} if c.author_id else None,
        'can_delete': bool(c.author_id == user.id or is_menu_admin(user)),
    }


class MealsView(APIView):
    permission_classes = [MealsPermission]
    module_code = MEALS_MODULE_CODE

    def require_org(self, request):
        if not request.user.organization_id:
            raise PermissionDenied('İstifadəçinin qurumu təyin edilməyib.')
        return request.user.organization_id

    def require_admin(self, request):
        if not is_menu_admin(request.user):
            raise PermissionDenied('Bu əməliyyat üçün menyu admini səlahiyyəti lazımdır.')

    def get_day(self, request, pk):
        org_id = self.require_org(request)
        return get_object_or_404(MenuDay, pk=pk, organization_id=org_id)


class WeekView(MealsView):
    """GET /api/meals/week/?start=YYYY-MM-DD - 7 günlük menyu, mənim cavablarım, sayğaclar, son cavab vaxtı."""

    def get(self, request):
        org_id = self.require_org(request)
        today = timezone.localdate()
        start = services.monday_of(parse_date(request.query_params['start'], 'start')) if request.query_params.get('start') else services.monday_of(today)
        dates = [start + dt.timedelta(days=i) for i in range(7)]
        days = {d.date: d for d in MenuDay.objects.filter(organization_id=org_id, date__in=dates).prefetch_related('items')}
        ids = [d.id for d in days.values()]
        counts = services.counts_for_days(org_id, ids) if ids else {}
        mine = dict(MealResponse.objects.filter(user=request.user, menu_day_id__in=ids).values_list('menu_day_id', 'will_eat'))
        comment_counts = {}
        if ids:
            from django.db.models import Count
            comment_counts = dict(MenuComment.objects.filter(menu_day_id__in=ids).values('menu_day_id').annotate(n=Count('id')).values_list('menu_day_id', 'n'))

        now = timezone.now()
        out = []
        for d in dates:
            day = days.get(d)
            row = {'date': d, 'is_today': d == today, 'is_past': d < today, 'has_menu': bool(day)}
            if day:
                row.update({
                    'id': day.id, 'note': day.note, 'items': [item_dict(i) for i in day.items.all()],
                    'my_response': mine.get(day.id), 'deadline': day.deadline, 'can_respond': day.is_open_for_responses(now),
                    'counts': counts[day.id], 'comment_count': comment_counts.get(day.id, 0),
                })
            out.append(row)

        # Banner üçün: cavab gözləyən ən yaxın gün (cavab verilməyib və vaxt bitməyib)
        pending = [r for r in out if r['has_menu'] and r['can_respond'] and r['my_response'] is None]
        upcoming = MenuDay.objects.filter(organization_id=org_id, date__gt=today).order_by('date')[:14]
        next_pending = None
        answered_ids = set(MealResponse.objects.filter(user=request.user, menu_day__in=upcoming).values_list('menu_day_id', flat=True))
        for day in upcoming:
            if day.id not in answered_ids and day.is_open_for_responses(now):
                next_pending = {'id': day.id, 'date': day.date, 'deadline': day.deadline}
                break

        return Response({
            'start': start, 'end': dates[-1], 'today': today, 'cutoff_hour': cutoff_hour(),
            'days': out, 'pending_in_week': len(pending), 'next_pending': next_pending,
            'is_admin': is_menu_admin(request.user), 'can_comment': is_department_head(request.user),
            'savings': services.savings(request.user, today),
        })


class RespondView(MealsView):
    """PUT /api/meals/days/<id>/response/ {will_eat: bool} · DELETE - cavabı geri götürür (vaxt bitməyibsə)."""

    def put(self, request, pk):
        day = self.get_day(request, pk)
        services.respond(request.user, day, request.data.get('will_eat'))
        return Response({'id': day.id, 'my_response': bool(request.data.get('will_eat')), **services.counts_for_days(day.organization_id, [day.id])[day.id]})

    def delete(self, request, pk):
        day = self.get_day(request, pk)
        services.clear_response(request.user, day)
        return Response({'id': day.id, 'my_response': None, **services.counts_for_days(day.organization_id, [day.id])[day.id]})


class BulkRespondView(MealsView):
    """POST /api/meals/respond/ {day_ids: [...], will_eat: bool} - bir neçə gün üçün birdən cavab."""

    def post(self, request):
        org_id = self.require_org(request)
        ids = request.data.get('day_ids')
        if not isinstance(ids, list) or not ids or any(not isinstance(i, int) or isinstance(i, bool) for i in ids):
            raise ValidationError({'day_ids': ['Günlərin ID siyahısı göndərilməlidir.']})
        days = list(MenuDay.objects.filter(id__in=ids, organization_id=org_id))
        done, skipped = services.respond_many(request.user, days, request.data.get('will_eat'))
        return Response({'done': done, 'skipped': skipped + [i for i in ids if i not in {d.id for d in days}]})


class CommentsView(MealsView):
    def get(self, request, pk):
        day = self.get_day(request, pk)
        comments = day.comments.select_related('author')
        return Response({'can_comment': is_department_head(request.user), 'comments': [comment_dict(c, request.user) for c in comments]})

    def post(self, request, pk):
        day = self.get_day(request, pk)
        comment = services.add_comment(request.user, day, request.data.get('body'))
        return Response(comment_dict(comment, request.user), status=status.HTTP_201_CREATED)


class CommentDetailView(MealsView):
    def delete(self, request, pk):
        org_id = self.require_org(request)
        comment = get_object_or_404(MenuComment, pk=pk, menu_day__organization_id=org_id)
        if comment.author_id != request.user.id and not is_menu_admin(request.user):
            raise PermissionDenied('Şərhi yalnız müəllifi və ya menyu admini silə bilər.')
        comment.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------- admin ---------------

class DayCreateView(MealsView):
    """POST /api/meals/days/ {date, note, items: [...]} - menyu yaradır (və ya həmin tarixin menyusunu yeniləyir)."""

    def post(self, request):
        self.require_admin(request)
        day, created = services.save_menu(request.user, parse_date(request.data.get('date')), request.data.get('items'), request.data.get('note'))
        return Response(self._detail(day), status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)

    @staticmethod
    def _detail(day):
        return {'id': day.id, 'date': day.date, 'note': day.note, 'items': [item_dict(i) for i in day.items.all()]}


class DayDetailView(MealsView):
    def get(self, request, pk):
        self.require_admin(request)
        return Response(DayCreateView._detail(self.get_day(request, pk)))

    def put(self, request, pk):
        self.require_admin(request)
        day = self.get_day(request, pk)
        day, _ = services.save_menu(request.user, day.date, request.data.get('items'), request.data.get('note', day.note))
        return Response(DayCreateView._detail(day))

    def delete(self, request, pk):
        self.require_admin(request)
        services.delete_day(request.user, self.get_day(request, pk))
        return Response(status=status.HTTP_204_NO_CONTENT)


class DayCopyView(MealsView):
    """POST /api/meals/days/<id>/copy/ {dates: [...]}"""

    def post(self, request, pk):
        self.require_admin(request)
        dates = request.data.get('dates')
        if not isinstance(dates, list) or not dates or len(dates) > 31:
            raise ValidationError({'dates': ['1-31 tarixdən ibarət siyahı göndərilməlidir.']})
        created, skipped = services.copy_day(request.user, self.get_day(request, pk), [parse_date(d, 'dates') for d in dates])
        return Response({'created': created, 'skipped': skipped})


class ReportView(MealsView):
    """GET /api/meals/admin/report/?date=YYYY-MM-DD - mətbəx hesabatı."""

    def get(self, request):
        self.require_admin(request)
        org_id = self.require_org(request)
        d = parse_date(request.query_params.get('date') or timezone.localdate().isoformat())
        day = MenuDay.objects.filter(organization_id=org_id, date=d).prefetch_related('items', 'responses').first()
        if not day:
            return Response({'date': d, 'has_menu': False})
        return Response({
            'date': d, 'has_menu': True, 'id': day.id, 'items': [item_dict(i) for i in day.items.all()], 'deadline': day.deadline,
            **services.day_report(day),
        })


class ReportExportView(MealsView):
    """GET /api/meals/admin/report/export/?from=&to= - mətbəx üçün Excel (xülasə + ad-ad siyahı)."""

    def get(self, request):
        self.require_admin(request)
        org_id = self.require_org(request)
        d_from = parse_date(request.query_params.get('from') or timezone.localdate().isoformat(), 'from')
        d_to = parse_date(request.query_params.get('to') or d_from.isoformat(), 'to')
        if d_to < d_from or (d_to - d_from).days > 62:
            raise ValidationError({'to': ['Tarix aralığı 1-63 gün olmalıdır.']})
        content = excel.build_report(org_id, d_from, d_to)
        resp = HttpResponse(content, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        resp['Content-Disposition'] = f'attachment; filename="yemek-hesabati-{d_from}_{d_to}.xlsx"'
        resp['X-Content-Type-Options'] = 'nosniff'
        return resp


class MenuTemplateView(MealsView):
    def get(self, request):
        self.require_admin(request)
        resp = HttpResponse(excel.build_template(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        resp['Content-Disposition'] = 'attachment; filename="menyu-sablon.xlsx"'
        resp['X-Content-Type-Options'] = 'nosniff'
        return resp


class MenuImportView(MealsView):
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        self.require_admin(request)
        dry_run = str(request.data.get('dry_run', '1')).lower() not in ('0', 'false', 'no')
        try:
            summary = excel.import_menus(request.user, request.FILES.get('file'), dry_run=dry_run)
        except excel.ImportErrors as exc:
            return Response({'ok': False, 'dry_run': dry_run, 'errors': exc.args[0]}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'ok': True, 'dry_run': dry_run, 'summary': summary, 'errors': []})
