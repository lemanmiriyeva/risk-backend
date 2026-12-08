"""
Excel: 1) mətbəx hesabatı (xülasə + ad-ad siyahı), 2) həftəlik menyu şablonu və onun idxalı.
Menyu idxalı "ya hamısı, ya heç nə" prinsipi ilə işləyir; `dry_run=True` yalnız yoxlayır.
"""
import datetime as dt
import io
import re
import zipfile
from collections import OrderedDict, defaultdict

from django.db import transaction
from django.utils import timezone
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from . import services
from .models import MenuDay, MenuItem

NAVY = '0F2647'
THIN = Side(style='thin', color='CBD4E1')
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_ROWS = 1500
MAX_ERRORS = 200
CATEGORY_LABELS = OrderedDict((label, code) for code, label in MenuItem.CATEGORY_CHOICES)
YES, NO = 'Bəli', 'Xeyr'


def _put(ws, row, col, value):
    """Düstur inyeksiyasının qarşısı: '=' ilə başlayan mətn düstur kimi yox, mətn kimi yazılır."""
    cell = ws.cell(row=row, column=col, value=value)
    if isinstance(value, str) and value[:1] in ('=', '+', '-', '@'):
        cell.data_type = 's'
    return cell


def _header(ws, titles, widths):
    for i, (t, w) in enumerate(zip(titles, widths), start=1):
        c = ws.cell(row=1, column=i, value=t)
        c.font = Font(bold=True, color='FFFFFF')
        c.fill = PatternFill('solid', start_color=NAVY)
        c.alignment = Alignment(wrap_text=True, vertical='center', horizontal='center')
        c.border = Border(top=THIN, bottom=THIN, left=THIN, right=THIN)
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.row_dimensions[1].height = 30
    ws.freeze_panes = 'A2'


# ----------------------------------------------------------------------------- hesabat

def build_report(org_id, d_from, d_to):
    wb = Workbook()
    summary = wb.active
    summary.title = 'Xülasə'
    _header(summary, ['Tarix', 'Həftənin günü', 'Menyu', 'Yeyəcək', 'Yeməyəcək', 'Cavab verməyib', 'Cəmi'], [13, 16, 70, 11, 12, 15, 9])
    people = wb.create_sheet('Siyahı')
    _header(people, ['Tarix', 'Struktur bölmə', 'Ad Soyad', 'Vəzifə', 'Cavab'], [13, 40, 30, 28, 18])

    weekdays = ['Bazar ertəsi', 'Çərşənbə axşamı', 'Çərşənbə', 'Cümə axşamı', 'Cümə', 'Şənbə', 'Bazar']
    days = MenuDay.objects.filter(organization_id=org_id, date__gte=d_from, date__lte=d_to).prefetch_related('items', 'responses').order_by('date')
    srow, prow = 2, 2
    label = {'eat': 'Yeyəcək', 'skip': 'Yeməyəcək', 'no_answer': 'Cavab verməyib'}
    for day in days:
        rep = services.day_report(day)
        t = rep['totals']
        menu = '; '.join(i.name for i in day.items.all())
        for col, v in enumerate([day.date.strftime('%d.%m.%Y'), weekdays[day.date.weekday()], menu, t['eat'], t['skip'], t['no_answer'], t['total']], start=1):
            _put(summary, srow, col, v).alignment = Alignment(wrap_text=True, vertical='top')
        srow += 1
        for state in ('eat', 'skip', 'no_answer'):
            for p in rep['people'][state]:
                for col, v in enumerate([day.date.strftime('%d.%m.%Y'), p['department'], p['full_name'], p['role'], label[state]], start=1):
                    _put(people, prow, col, v)
                prow += 1
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ----------------------------------------------------------------------------- şablon

def build_template():
    wb = Workbook()
    guide = wb.active
    guide.title = 'Təlimat'
    ws = wb.create_sheet('Menyu')
    _header(ws, ['Tarix (GG.AA.İİİİ) *', 'Kateqoriya *', 'Yeməyin adı *', 'Kalori (kkal)', 'Vegetarian', 'Allergenlər', 'Günün qeydi'], [20, 18, 42, 14, 14, 24, 36])
    dv = DataValidation(type='list', formula1='"' + ','.join(CATEGORY_LABELS) + '"', allow_blank=True, showErrorMessage=True, error='Siyahıdan seçin')
    dv.add('B2:B1000')
    dv2 = DataValidation(type='list', formula1=f'"{YES},{NO}"', allow_blank=True, showErrorMessage=True, error='Bəli və ya Xeyr')
    dv2.add('E2:E1000')
    dv3 = DataValidation(type='whole', operator='between', formula1='0', formula2='5000', allow_blank=True, showErrorMessage=True, error='0-5000 arası tam ədəd')
    dv3.add('D2:D1000')
    for v in (dv, dv2, dv3):
        ws.add_data_validation(v)
    for col in 'A':
        for r in range(2, 1001):
            ws[f'A{r}'].number_format = 'DD.MM.YYYY'

    lines = [
        ('Həftəlik / aylıq menyu Excel şablonu', 'title'), ('', None), ('Necə doldurmalı', 'h'),
        ('1. «Menyu» vərəqinin hər sətri bir yeməkdir. Eyni tarixə bir neçə sətir yazın (şorba, əsas yemək, salat ...).', None),
        ('2. Tarix GG.AA.İİİİ (məs. 14.05.2026) və ya İİİİ-AA-GG formatında yazılır. Keçmiş tarix qəbul edilmir.', None),
        ('3. «Günün qeydi» yalnız həmin tarixin istənilən sətirində yazıla bilər (məs. «Bayram menyusu»).', None),
        ('4. Fayl əvvəlcə yoxlanılır, xətalar sətir nömrəsi ilə göstərilir. Bir sətirdə belə xəta varsa heç nə yazılmır.', None),
        ('5. Faylda olan tarixlərin menyusu TAMAMİLƏ əvəz olunur (əməkdaşların verdiyi cavablar saxlanılır).', None),
        ('', None), ('Kateqoriyalar: ' + ', '.join(CATEGORY_LABELS), None),
        (f'Vegetarian: {YES} / {NO}. Kalori: 0-5000. Fayl .xlsx, 2 MB-dan kiçik, ən çox {MAX_ROWS} sətir.', None),
    ]
    guide.column_dimensions['A'].width = 120
    for i, (text, kind) in enumerate(lines, start=1):
        c = guide.cell(row=i, column=1, value=text)
        c.alignment = Alignment(wrap_text=True, vertical='top')
        if kind == 'title':
            c.font = Font(bold=True, size=15, color=NAVY)
        elif kind == 'h':
            c.font = Font(bold=True, size=12, color=NAVY)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ----------------------------------------------------------------------------- idxal

class ImportErrors(Exception):
    pass


def _norm_header(text):
    """Başlığın müqayisə forması. Qeyd: Python-da 'İ'.casefold() iki simvol verir ('i̇'), ona görə İ/I/ı əvvəlcədən 'i'-yə gətirilir."""
    s = re.sub(r'\s*\*\s*$', '', str(text or '')).strip()
    return s.replace('İ', 'i').replace('I', 'i').replace('ı', 'i').casefold()


def _fail(message, row=0, sheet=''):
    raise ImportErrors([{'sheet': sheet, 'row': row, 'message': message}])


def _clean(v, limit=None):
    if v is None:
        return ''
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    text = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', str(v)).strip()
    return text[:limit] if limit else text


def _parse_date(v):
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    text = _clean(v)
    for fmt in ('%d.%m.%Y', '%Y-%m-%d', '%d/%m/%Y'):
        try:
            return dt.datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _read(upload):
    if not upload:
        _fail('Fayl seçilməyib.')
    if not (upload.name or '').lower().endswith('.xlsx'):
        _fail('Yalnız .xlsx formatı qəbul edilir.')
    if upload.size > MAX_FILE_BYTES:
        _fail('Fayl ölçüsü 2 MB-dan çox ola bilməz.')
    data = upload.read()
    if not data.startswith(b'PK\x03\x04'):
        _fail('Fayl düzgün .xlsx deyil.')
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            if 'xl/workbook.xml' not in zf.namelist():
                _fail('Fayl Excel iş kitabı deyil.')
            if sum(i.file_size for i in zf.infolist()) > 100 * 1024 * 1024:
                _fail('Fayl həddindən artıq böyükdür.')
        return load_workbook(io.BytesIO(data), data_only=True)
    except zipfile.BadZipFile:
        _fail('Fayl zədələnib.')
    except ImportErrors:
        raise
    except Exception:
        _fail('Excel faylını oxumaq mümkün olmadı.')


def import_menus(user, upload, dry_run=True):
    org_id = user.organization_id
    if not org_id:
        _fail('İstifadəçinin qurumu təyin edilməyib.')
    wb = _read(upload)
    if 'Menyu' not in wb.sheetnames:
        _fail('«Menyu» vərəqi tapılmadı - rəsmi şablondan istifadə edin.')
    ws = wb['Menyu']
    head = [_norm_header(c.value) for c in next(ws.iter_rows(min_row=1, max_row=1))]
    wanted = {'date': 'Tarix (GG.AA.İİİİ)', 'category': 'Kateqoriya', 'name': 'Yeməyin adı', 'calories': 'Kalori (kkal)',
              'veg': 'Vegetarian', 'allergens': 'Allergenlər', 'note': 'Günün qeydi'}
    idx = {k: head.index(_norm_header(v)) for k, v in wanted.items() if _norm_header(v) in head}
    missing = [wanted[k] for k in ('date', 'category', 'name') if k not in idx]
    if missing:
        _fail('Şablonun başlıqları dəyişdirilib və ya çatmır: ' + ', '.join(missing), 1, 'Menyu')

    errors, plans, notes = [], defaultdict(list), {}
    today = timezone.localdate()
    seen_rows = 0
    for rn, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        if all(v is None or str(v).strip() == '' for v in row):
            continue
        seen_rows += 1
        if seen_rows > MAX_ROWS:
            errors.append({'sheet': 'Menyu', 'row': rn, 'message': f'Ən çox {MAX_ROWS} sətir ola bilər.'})
            break
        get = lambda k: row[idx[k]] if k in idx and idx[k] < len(row) else None
        before = len(errors)
        d = _parse_date(get('date'))
        if not d:
            errors.append({'sheet': 'Menyu', 'row': rn, 'message': f'Tarix tanınmadı (daxil edilən: {_clean(get("date")) or "boş"}). GG.AA.İİİİ formatından istifadə edin.'})
        elif d < today:
            errors.append({'sheet': 'Menyu', 'row': rn, 'message': f'{d:%d.%m.%Y} keçmiş tarixdir.'})
        cat = CATEGORY_LABELS.get(_clean(get('category')))
        if not cat:
            errors.append({'sheet': 'Menyu', 'row': rn, 'message': '«Kateqoriya» siyahıdan seçilməlidir: ' + ', '.join(CATEGORY_LABELS) + '.'})
        name = _clean(get('name'), 150)
        if not name:
            errors.append({'sheet': 'Menyu', 'row': rn, 'message': '«Yeməyin adı» məcburidir.'})
        cal_raw = get('calories')
        cal = None
        if _clean(cal_raw):
            try:
                f = float(str(cal_raw).replace(',', '.'))
                cal = int(f) if f.is_integer() and 0 <= f <= 5000 else None
            except ValueError:
                cal = None
            if cal is None:
                errors.append({'sheet': 'Menyu', 'row': rn, 'message': '«Kalori» 0-5000 arası tam ədəd olmalıdır.'})
        veg_raw = _clean(get('veg')).casefold()
        if veg_raw not in ('', YES.casefold(), NO.casefold()):
            errors.append({'sheet': 'Menyu', 'row': rn, 'message': f'«Vegetarian» yalnız {YES} və ya {NO} ola bilər.'})
        if len(errors) == before:
            plans[d].append(dict(category=cat, name=name, calories=cal, is_vegetarian=veg_raw == YES.casefold(), allergens=_clean(get('allergens'), 120)))
            note = _clean(get('note'), 300)
            if note:
                notes.setdefault(d, note)
    if not plans and not errors:
        errors.append({'sheet': 'Menyu', 'row': 0, 'message': 'Faylda heç bir yemək sətri tapılmadı.'})
    for d, items in plans.items():
        if len(items) > services.MAX_ITEMS_PER_DAY:
            errors.append({'sheet': 'Menyu', 'row': 0, 'message': f'{d:%d.%m.%Y}: bir gündə ən çox {services.MAX_ITEMS_PER_DAY} yemək ola bilər.'})
    if errors:
        extra = [{'sheet': '', 'row': 0, 'message': f'Daha {len(errors) - MAX_ERRORS} xəta göstərilmir.'}] if len(errors) > MAX_ERRORS else []
        raise ImportErrors(errors[:MAX_ERRORS] + extra)

    summary = {'days_created': 0, 'days_updated': 0, 'items': 0}
    with transaction.atomic():
        for d in sorted(plans):
            _, created = services.save_menu(user, d, plans[d], notes.get(d, ''))
            summary['days_created' if created else 'days_updated'] += 1
            summary['items'] += len(plans[d])
        if dry_run:
            transaction.set_rollback(True)
    return summary
