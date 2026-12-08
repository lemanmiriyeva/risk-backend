import logging
from collections import defaultdict
from datetime import date, timedelta

from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError

from authentication.models import User
from notifications.models import Notification
from notifications.services import notify_many

from .models import MealResponse, MenuComment, MenuDay, MenuItem, cutoff_hour
from .permissions import MEALS_MODULE_CODE, is_department_head

logger = logging.getLogger('colored')

MAX_ITEMS_PER_DAY = 30
MAX_COMMENT_LENGTH = 1000
MEALS_LINK = '/yemek'


class Conflict(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_detail = 'Əməliyyat mövcud vəziyyətdə mümkün deyil.'
    default_code = 'conflict'


def full_name(user):
    if not user:
        return ''
    return ' '.join(p for p in (user.firstname, user.lastname) if p) or user.username


def monday_of(d):
    return d - timedelta(days=d.weekday())


def org_users(org_id):
    return User.objects.filter(is_active=True, is_approved=True, organization_id=org_id)


def menu_admins(org_id):
    return User.objects.filter(is_active=True, organization_id=org_id, administered_modules__code=MEALS_MODULE_CODE).distinct()


# --------------------------------------------------------------------------- #
#  Cavablar (Yeyəcəyəm / Yeməyəcəyəm)
# --------------------------------------------------------------------------- #

def ensure_can_respond(user, day, now=None):
    if day.organization_id != user.organization_id:
        raise PermissionDenied('Bu menyu sizin qurumunuza aid deyil.')
    if not day.is_open_for_responses(now):
        raise Conflict(
            f'Cavab vermə vaxtı bitib: {day.date.strftime("%d.%m.%Y")} tarixli menyu üçün cavab '
            f'bir gün əvvəl saat {cutoff_hour():02d}:00-a qədər qəbul edilir.'
        )


def respond(user, day, will_eat, now=None):
    if not isinstance(will_eat, bool):
        raise ValidationError({'will_eat': ['true (yeyəcəyəm) və ya false (yeməyəcəyəm) göndərilməlidir.']})
    ensure_can_respond(user, day, now)
    MealResponse.objects.update_or_create(menu_day=day, user=user, defaults={'will_eat': will_eat, 'updated_at': timezone.now()})


def clear_response(user, day, now=None):
    ensure_can_respond(user, day, now)
    MealResponse.objects.filter(menu_day=day, user=user).delete()


def respond_many(user, days, will_eat, now=None):
    """Həftənin bir neçə günü üçün birdən cavab. Vaxtı bitmiş günlər atlanır və ayrıca qaytarılır."""
    done, skipped = [], []
    for day in days:
        try:
            respond(user, day, will_eat, now)
            done.append(day.id)
        except (Conflict, PermissionDenied):
            skipped.append(day.id)
    return done, skipped


# --------------------------------------------------------------------------- #
#  Sayğaclar və hesabat
# --------------------------------------------------------------------------- #

def counts_for_days(org_id, day_ids):
    """{day_id: {eat, skip, no_answer, total}} - bir sorğu ilə."""
    total = org_users(org_id).count()
    rows = MealResponse.objects.filter(menu_day_id__in=day_ids, user__is_active=True, user__is_approved=True).values('menu_day_id').annotate(
        eat=Count('id', filter=Q(will_eat=True)), skip=Count('id', filter=Q(will_eat=False)),
    )
    out = {i: {'eat': 0, 'skip': 0, 'no_answer': total, 'total': total} for i in day_ids}
    for r in rows:
        out[r['menu_day_id']] = {'eat': r['eat'], 'skip': r['skip'], 'no_answer': total - r['eat'] - r['skip'], 'total': total}
    return out


def day_report(day):
    """Mətbəx hesabatı: ümumi saylar, struktur bölmə üzrə bölgü və adlar siyahısı."""
    users = list(org_users(day.organization_id).select_related('department', 'role'))
    answers = {r.user_id: r.will_eat for r in day.responses.all()}
    groups = defaultdict(lambda: {'eat': 0, 'skip': 0, 'no_answer': 0})
    people = {'eat': [], 'skip': [], 'no_answer': []}
    for u in users:
        state = 'no_answer' if u.id not in answers else ('eat' if answers[u.id] else 'skip')
        dept = u.department.title if u.department_id else 'Struktur bölməsi təyin edilməyib'
        groups[dept][state] += 1
        people[state].append({
            'id': u.id, 'full_name': full_name(u), 'department': dept, 'role': u.role.title if u.role_id else '',
        })
    for lst in people.values():
        lst.sort(key=lambda p: (p['department'], p['full_name']))
    totals = {k: len(v) for k, v in people.items()}
    totals['total'] = len(users)
    return {
        'totals': totals,
        'departments': [{'department': d, **c, 'total': c['eat'] + c['skip'] + c['no_answer']} for d, c in sorted(groups.items())],
        'people': people,
    }


def savings(user, today=None):
    """«Qənaət»: bu ay (keçmiş günlər üzrə) «yeməyəcəyəm» deyilən porsiyalar - israfın qarşısı alınır."""
    today = today or timezone.localdate()
    first = today.replace(day=1)
    base = MealResponse.objects.filter(
        menu_day__organization_id=user.organization_id, menu_day__date__gte=first, menu_day__date__lt=today, will_eat=False,
    )
    return {'month_start': first, 'my_skipped': base.filter(user=user).count(), 'org_skipped': base.count()}


# --------------------------------------------------------------------------- #
#  Şərhlər (yalnız struktur bölmə rəhbərləri)
# --------------------------------------------------------------------------- #

def add_comment(user, day, body):
    if day.organization_id != user.organization_id:
        raise PermissionDenied('Bu menyu sizin qurumunuza aid deyil.')
    if not is_department_head(user):
        raise PermissionDenied('Menyuya şərhi yalnız struktur bölmə rəhbərləri yaza bilər.')
    body = (body or '').strip()
    if not body:
        raise ValidationError({'body': ['Şərh boş ola bilməz.']})
    if len(body) > MAX_COMMENT_LENGTH:
        raise ValidationError({'body': [f'Şərh ən çox {MAX_COMMENT_LENGTH} simvol ola bilər.']})
    comment = MenuComment.objects.create(menu_day=day, author=user, body=body)
    try:
        notify_many(menu_admins(day.organization_id).exclude(id=user.id), title=f'Menyuya yeni şərh ({day.date:%d.%m.%Y})',
                    body=f'{full_name(user)}: {body[:200]}', notification_type=Notification.TYPE_OTHER, link=MEALS_LINK, related_app='meals')
    except Exception as exc:
        logger.error(f'Menyu şərhi bildirişi göndərilmədi: {exc}')
    return comment


# --------------------------------------------------------------------------- #
#  Menyunun yazılması (admin)
# --------------------------------------------------------------------------- #

def clean_items(raw_items):
    if not isinstance(raw_items, list) or not raw_items:
        raise ValidationError({'items': ['Menyuda ən azı bir yemək olmalıdır.']})
    if len(raw_items) > MAX_ITEMS_PER_DAY:
        raise ValidationError({'items': [f'Bir gündə ən çox {MAX_ITEMS_PER_DAY} yemək ola bilər.']})
    cats = dict(MenuItem.CATEGORY_CHOICES)
    cleaned, errors = [], []
    for idx, it in enumerate(raw_items, start=1):
        if not isinstance(it, dict):
            errors.append(f'{idx}-ci mövqe düzgün deyil.')
            continue
        name = str(it.get('name') or '').strip()
        cat = it.get('category') or MenuItem.CAT_MAIN
        cal = it.get('calories')
        if not name:
            errors.append(f'{idx}-ci mövqe: yeməyin adı məcburidir.')
        if len(name) > 150:
            errors.append(f'{idx}-ci mövqe: ad 150 simvoldan uzun ola bilməz.')
        if cat not in cats:
            errors.append(f'{idx}-ci mövqe: yanlış kateqoriya.')
        if cal in ('', None):
            cal = None
        else:
            if isinstance(cal, bool) or not isinstance(cal, int) or not 0 <= cal <= 5000:
                errors.append(f'{idx}-ci mövqe: kalori 0-5000 arası tam ədəd olmalıdır.')
        cleaned.append(dict(
            category=cat, name=name[:150], calories=cal if isinstance(cal, int) and not isinstance(cal, bool) else None,
            is_vegetarian=bool(it.get('is_vegetarian')), allergens=str(it.get('allergens') or '').strip()[:120],
        ))
    if errors:
        raise ValidationError({'items': errors})
    return cleaned


def _check_date(d, creating=True):
    if d < timezone.localdate():
        raise ValidationError({'date': ['Keçmiş tarix üçün menyu yazıla və ya dəyişdirilə bilməz.']})


@transaction.atomic
def save_menu(user, menu_date, items, note='', replace_day=None):
    """Günün menyusunu yaradır və ya (varsa) yeniləyir. Mövcud cavablar saxlanılır."""
    org_id = user.organization_id
    if not org_id:
        raise PermissionDenied('İstifadəçinin qurumu təyin edilməyib.')
    _check_date(menu_date)
    cleaned = clean_items(items)
    day, created = MenuDay.objects.get_or_create(organization_id=org_id, date=menu_date, defaults={'created_by': user})
    day.note = (note or '').strip()[:300]
    day.save()
    day.items.all().delete()
    MenuItem.objects.bulk_create([MenuItem(menu_day=day, order=i, **c) for i, c in enumerate(cleaned)])
    return day, created


@transaction.atomic
def copy_day(user, source, target_dates):
    """Menyunu başqa tarixlərə kopyalayır (artıq menyusu olan tarixlər atlanır)."""
    created, skipped = [], []
    items = [dict(category=i.category, name=i.name, calories=i.calories, is_vegetarian=i.is_vegetarian, allergens=i.allergens) for i in source.items.all()]
    for d in sorted(set(target_dates)):
        if d < timezone.localdate() or d == source.date:
            skipped.append(d)
            continue
        if MenuDay.objects.filter(organization_id=source.organization_id, date=d).exists():
            skipped.append(d)
            continue
        save_menu(user, d, items, source.note)
        created.append(d)
    return created, skipped


def delete_day(user, day):
    _check_date(day.date)
    day.delete()


# --------------------------------------------------------------------------- #
#  Xatırlatma (cron / celery beat ilə çağırılır)
# --------------------------------------------------------------------------- #

def send_reminders(now=None):
    """
    Son cavab vaxtına yaxın (növbəti 3 saat ərzində bitən) menyular üçün hələ cavab verməyənlərə bildiriş göndərir.
    Eyni gün üçün təkrar göndərmir. Qaytarır: göndərilən bildiriş sayı.
    """
    now = now or timezone.now()
    sent = 0
    for day in MenuDay.objects.filter(date__gte=now.date()).select_related('organization'):
        dl = day.deadline
        if not (now < dl <= now + timedelta(hours=3)):
            continue
        title = f'Sabahkı menyu üçün cavab verməmisiniz ({day.date:%d.%m.%Y})'
        answered = day.responses.values_list('user_id', flat=True)
        already = Notification.objects.filter(related_app='meals', related_object_id=day.id).values_list('recipient_id', flat=True)
        targets = org_users(day.organization_id).exclude(id__in=answered).exclude(id__in=already)
        for u in targets:
            notify_many([u], title=title, body=f'Cavab vermə vaxtı saat {cutoff_hour():02d}:00-da bitir.',
                        notification_type=Notification.TYPE_OTHER, link=MEALS_LINK, related_app='meals', related_object_id=day.id)
            sent += 1
    return sent
