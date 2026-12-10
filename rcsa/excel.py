"""
Excel şablonu (yüklə) və doldurulmuş şablonun idxalı (yüklə).

Şablon 4 vərəqdən ibarətdir:
  Risklər          - risk reyestri (Təyinat, aktivin dəyəri, ehtimal, təsir, emal variantı, inventar ...)
  Nəzarətlər       - Nəzarət Kataloqu (Control ID, ad, növ, icra xarakteri, sahib, tezlik ...)
  Risk-Nəzarət     - risklə nəzarət arasında M:N əlaqə
  Siyahılar        - gizli köməkçi vərəq (açılan siyahılar üçün)
Milli hüquqi istinad sahəsi YOXDUR; Beynəlxalq çərçivə istinadı sütunu yalnız settings.RISK_SHOW_INTERNATIONAL_FRAMEWORK=True olanda əlavə olunur.

İdxal "ya hamısı, ya heç nə" prinsipi ilə işləyir: bir sətirdə xəta varsa heç nə yazılmır, xətalar sətir nömrəsi ilə qaytarılır.
`dry_run=True` yalnız yoxlayır və nəticəni göstərir.
"""
import io
import re
import zipfile
import datetime
from collections import OrderedDict
from types import SimpleNamespace

from django.conf import settings
from django.db import transaction
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from authentication.models import User
from inventory.models import Inventory
from risk import services as risk_services
from risk.models import Risk

from . import services
from .models import Control, RiskControl

MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_ROWS = 2000
MAX_ERRORS = 200
DATA_ROWS_FOR_VALIDATION = 1000

SHEET_GUIDE, SHEET_RISKS, SHEET_CONTROLS, SHEET_LINKS, SHEET_LISTS = 'Təlimat', 'Risklər', 'Nəzarətlər', 'Risk-Nəzarət', 'Siyahılar'

NAVY, GOLD, GRAY = '0F2647', 'C99A1E', 'EEF2F8'
THIN = Side(style='thin', color='CBD4E1')

TREATMENT_LABELS = OrderedDict((label, code) for code, label in Risk.TREATMENT_CHOICES)
TYPE_LABELS = OrderedDict((label, code) for code, label in Control.TYPE_CHOICES)
AUTOMATION_LABELS = OrderedDict((label, code) for code, label in Control.AUTOMATION_CHOICES)
FREQUENCY_LABELS = OrderedDict((label, code) for code, label in Control.FREQUENCY_CHOICES)


def show_framework():
    return bool(getattr(settings, 'RISK_SHOW_INTERNATIONAL_FRAMEWORK', False))


# ---- sütun təyinatları: (açar, başlıq, məcburi, en) ----
def risk_columns():
    cols = [
        ('designation', 'Təyinat *', True, 38),
        ('legal_basis', 'Hüquqi əsas', False, 28),
        ('asset_value', 'Aktivin dəyəri (1-5) *', True, 16),
        ('probability', 'Ehtimal (1-5) *', True, 14),
        ('impact', 'Təsir (1-5) *', True, 14),
        ('treatment_option', 'Emal variantı *', True, 22),
        ('residual_risk', 'Qalıq risk (mətn)', False, 28),
        ('update_frequency', 'Yenilənmə tarixi/tezliyi', False, 22),
        ('incident_notification_notes', 'İnsident bildirişi qeydləri', False, 30),
        ('standard_references', 'Standartlara istinadlar', False, 30),
        ('inventory', 'İnventar *', True, 34),
    ]
    if show_framework():
        cols.insert(2, ('international_framework', 'Beynəlxalq çərçivə istinadı', False, 28))
    return cols


CONTROL_COLUMNS = [
    ('code', 'Control ID', False, 14), ('title', 'Nəzarətin adı *', True, 38), ('control_type', 'Növ *', True, 14),
    ('automation', 'İcra xarakteri *', True, 24), ('owner', 'Nəzarət sahibi (istifadəçi adı)', False, 26),
    ('policy_clause', 'Daxili siyasət bəndi', False, 22), ('min_requirements_clause', 'Minimum tələblər bəndi', False, 22),
    ('doc_coverage', 'Nəzəri sənəd əhatəsi', False, 24), ('test_methodology', 'Test metodologiyası', False, 36),
    ('frequency', 'Yoxlama tezliyi', False, 16),
]
LINK_COLUMNS = [('risk', 'Risk (təyinat) *', True, 44), ('control', 'Control ID *', True, 16)]


def _norm_header(text):
    return re.sub(r'\s*\*\s*$', '', str(text or '')).strip().casefold()


def _put(ws, row, col, value):
    """Düstur inyeksiyasının qarşısı: '=' ilə başlayan mətn düstur kimi yox, mətn kimi yazılır."""
    cell = ws.cell(row=row, column=col, value=value)
    if isinstance(value, str) and value[:1] in ('=', '+', '-', '@'):
        cell.data_type = 's'
    return cell


def _header(ws, columns):
    fill = PatternFill('solid', start_color=NAVY)
    for idx, (_, title, required, width) in enumerate(columns, start=1):
        c = ws.cell(row=1, column=idx, value=title)
        c.font = Font(bold=True, color='FFFFFF')
        c.fill = PatternFill('solid', start_color=NAVY if required else '48608A')
        c.alignment = Alignment(wrap_text=True, vertical='center', horizontal='center')
        c.border = Border(top=THIN, bottom=THIN, left=THIN, right=THIN)
        ws.column_dimensions[get_column_letter(idx)].width = width
    ws.row_dimensions[1].height = 34
    ws.freeze_panes = 'A2'


def _list_validation(ws, formula, col_idx, last_row=DATA_ROWS_FOR_VALIDATION + 1, error='Siyahıdan seçin'):
    dv = DataValidation(type='list', formula1=formula, allow_blank=True, showErrorMessage=True, errorTitle='Yanlış dəyər', error=error)
    dv.add(f'{get_column_letter(col_idx)}2:{get_column_letter(col_idx)}{last_row}')
    ws.add_data_validation(dv)


def _scale_validation(ws, col_idx):
    dv = DataValidation(type='whole', operator='between', formula1='1', formula2='5', allow_blank=True, showErrorMessage=True,
                        errorTitle='Yanlış dəyər', error='Yalnız 1, 2, 3, 4 və ya 5 tam ədədi daxil edin')
    dv.add(f'{get_column_letter(col_idx)}2:{get_column_letter(col_idx)}{DATA_ROWS_FOR_VALIDATION + 1}')
    ws.add_data_validation(dv)


def _inline(labels):
    return '"' + ','.join(labels) + '"'


def build_template(organization_id, prefill=False, scope='all'):
    wb = Workbook()
    guide = wb.active
    guide.title = SHEET_GUIDE
    ws_r = wb.create_sheet(SHEET_RISKS)
    ws_c = wb.create_sheet(SHEET_CONTROLS)
    ws_l = wb.create_sheet(SHEET_LINKS)
    ws_s = wb.create_sheet(SHEET_LISTS)

    rcols = risk_columns()
    _header(ws_r, rcols)
    _header(ws_c, CONTROL_COLUMNS)
    _header(ws_l, LINK_COLUMNS)

    # --- köməkçi siyahılar ---
    inventories = [f'{i.inventory_number} — {i.product_name}' for i in Inventory.objects.order_by('inventory_number')]
    risks = list(Risk.objects.filter(organization_id=organization_id).order_by('designation'))
    controls = list(Control.objects.filter(organization_id=organization_id, is_active=True).select_related('owner').order_by('code'))
    _put(ws_s, 1, 1, 'İnventarlar')
    _put(ws_s, 1, 2, 'Mövcud risklər')
    _put(ws_s, 1, 3, 'Mövcud Control ID-lər')
    for i, v in enumerate(inventories, start=2):
        _put(ws_s, i, 1, v)
    for i, r in enumerate(risks, start=2):
        _put(ws_s, i, 2, r.designation)
    for i, c in enumerate(controls, start=2):
        _put(ws_s, i, 3, c.code)
    for col in 'ABC':
        ws_s.column_dimensions[col].width = 50
    ws_s.sheet_state = 'hidden'

    keys = [k for k, *_ in rcols]
    col_of = {k: keys.index(k) + 1 for k in keys}
    for k in ('asset_value', 'probability', 'impact'):
        _scale_validation(ws_r, col_of[k])
    _list_validation(ws_r, _inline(TREATMENT_LABELS), col_of['treatment_option'])
    if inventories:
        _list_validation(ws_r, f"='{SHEET_LISTS}'!$A$2:$A${len(inventories) + 1}", col_of['inventory'])
    _list_validation(ws_c, _inline(TYPE_LABELS), 3)
    _list_validation(ws_c, _inline(AUTOMATION_LABELS), 4)
    _list_validation(ws_c, _inline(FREQUENCY_LABELS), 10)
    if risks:
        _list_validation(ws_l, f"='{SHEET_LISTS}'!$B$2:$B${len(risks) + 1}", 1)
    if controls:
        _list_validation(ws_l, f"='{SHEET_LISTS}'!$C$2:$C${len(controls) + 1}", 2)

    # --- mövcud məlumatla doldurulmuş şablon (redaktə edib yenidən yükləmək üçün) ---
    if prefill:
        treat = {code: label for label, code in TREATMENT_LABELS.items()}
        for row, r in enumerate(risks, start=2):
            inv = f'{r.inventory.inventory_number} — {r.inventory.product_name}'
            values = {
                'designation': r.designation, 'legal_basis': r.legal_basis, 'international_framework': r.international_framework,
                'asset_value': r.asset_value, 'probability': r.probability, 'impact': r.impact,
                'treatment_option': treat.get(r.treatment_option, ''), 'residual_risk': r.residual_risk,
                'update_frequency': r.update_frequency, 'incident_notification_notes': r.incident_notification_notes,
                'standard_references': r.standard_references, 'inventory': inv,
            }
            for k in keys:
                _put(ws_r, row, col_of[k], values.get(k))
        t, a, f = ({c: l for l, c in d.items()} for d in (TYPE_LABELS, AUTOMATION_LABELS, FREQUENCY_LABELS))
        for row, c in enumerate(controls, start=2):
            vals = [c.code, c.title, t.get(c.control_type, ''), a.get(c.automation, ''), c.owner.username if c.owner else '',
                    c.policy_clause, c.min_requirements_clause, c.doc_coverage, c.test_methodology, f.get(c.frequency, '')]
            for col, v in enumerate(vals, start=1):
                _put(ws_c, row, col, v)
        links = RiskControl.objects.filter(risk__organization_id=organization_id, control__is_active=True).select_related('risk', 'control').order_by('risk__designation', 'control__code')
        for row, l in enumerate(links, start=2):
            _put(ws_l, row, 1, l.risk.designation)
            _put(ws_l, row, 2, l.control.code)

    if scope == 'risks':
        wb.remove(ws_c)
        wb.remove(ws_l)
    _write_guide(guide, rcols)
    guide.sheet_properties.tabColor = GOLD
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _write_guide(ws, rcols):
    lines = [
        ('RCSA - Risk və Nəzarət məlumatlarının Excel şablonu', 'title'),
        ('', None),
        ('Necə doldurmalı', 'h'),
        ('1. «Risklər», «Nəzarətlər» və «Risk-Nəzarət» vərəqlərini doldurun. Vərəqlərin adlarını və 1-ci sətirdəki başlıqları dəyişməyin.', None),
        ('2. * ilə işarələnmiş sütunlar məcburidir. Açılan siyahısı olan xanalarda dəyəri siyahıdan seçin.', None),
        ('3. Doldurulmuş faylı proqramda «Excel yüklə» bölməsindən yükləyin. Əvvəlcə fayl yoxlanılır və xətalar sətir nömrəsi ilə göstərilir; heç bir xəta yoxdursa təsdiqləyib daxil edirsiniz.', None),
        ('4. Fayl «ya hamısı, ya heç nə» prinsipi ilə qəbul edilir: bir sətirdə belə xəta varsa heç nə yazılmır.', None),
        ('', None),
        ('Qaydalar', 'h'),
        ('• Aktivin dəyəri, Ehtimal və Təsir yalnız 1, 2, 3, 4, 5 tam ədədləri ola bilər (kəsr, 0, mənfi və mətn qəbul edilmir).', None),
        ('• Təbii risk = Aktivin dəyəri × Ehtimal × Təsir (maksimum 125). Proqram özü hesablayır, sütun yoxdur.', None),
        ('• Risk eyni «Təyinat» ilə mövcuddursa yenilənir, yoxdursa yaradılır (təkrar yükləmə dublikat yaratmır).', None),
        ('• Control ID boş buraxılsa avtomatik verilir (CTRL-001, CTRL-002 ...). «Risk-Nəzarət» vərəqində istinad etmək üçün yeni nəzarətin Control ID-sini özünüz yazın (məs. CTRL-005 və ya CTRL-005.1).', None),
        ('• «Risk-Nəzarət» vərəqi yalnız əlaqə ƏLAVƏ edir, mövcud əlaqələri silmir. Bir riskə çox nəzarət, bir nəzarətə çox risk bağlana bilər.', None),
        ('• Nəzarət sahibi: sistemdəki istifadəçi adı (eyni qurumun əməkdaşı).', None),
        ('• Əməkdaşlar mövcud inventar siyahısından (İnventar sütunu) seçilir.', None),
        ('• Fayl .xlsx formatında, 5 MB-dan kiçik, hər vərəqdə ən çox 2000 sətir olmalıdır.', None),
        ('• Rəsmi «Risk Reyestri RCSA» iş kitabını (vərəqlər: «Risklər reyestri», «RCSA», «Aktivlər və Texnologiyalar», «CERT Kataloqu») də birbaşa yükləyə bilərsiniz: '
         '«Risklər reyestri» vərəqi risk cədvəlinə, «RCSA» vərəqi nəzarət kataloquna və risk-nəzarət əlaqələrinə (Risk ID ↔ Control ID) düşür. '
         'Aktiv ID inventar nömrəsi və ya məhsulun adı ilə inventarda tapılmalıdır. Risk səhifəsindən yükləmədə yalnız risk vərəqi işlənir.', None),
        ('', None),
        ('Risk emal variantları: ' + ', '.join(TREATMENT_LABELS), None),
        ('Nəzarət növləri: ' + ', '.join(TYPE_LABELS), None),
        ('İcra xarakteri: ' + ', '.join(AUTOMATION_LABELS), None),
        ('Yoxlama tezliyi: ' + ', '.join(FREQUENCY_LABELS), None),
    ]
    ws.column_dimensions['A'].width = 130
    for i, (text, kind) in enumerate(lines, start=1):
        c = ws.cell(row=i, column=1, value=text)
        c.alignment = Alignment(wrap_text=True, vertical='top')
        if kind == 'title':
            c.font = Font(bold=True, size=15, color=NAVY)
        elif kind == 'h':
            c.font = Font(bold=True, size=12, color=NAVY)
            c.fill = PatternFill('solid', start_color=GRAY)


# --------------------------------------------------------------------------- #
#  İdxal
# --------------------------------------------------------------------------- #

# "Risk Reyestri RCSA v25" iş kitabının vərəqləri (həm Risk, həm RCSA səhifəsindən birbaşa yüklənə bilər)
V25_RISKS, V25_RCSA, V25_ASSETS, V25_CERT = 'Risklər reyestri', 'RCSA', 'Aktivlər və Texnologiyalar', 'CERT Kataloqu'

_AZ_I = str.maketrans({'İ': 'i', 'I': 'i', 'ı': 'i'})


def _hnorm(text):
    """Başlıq müqayisəsi üçün: sətir keçidləri/artıq boşluqlar silinir, İ/I/ı -> i, kiçik hərf."""
    return re.sub(r'\s+', ' ', str(text or '').translate(_AZ_I)).strip().lower()


V25_RISK_HEADERS = OrderedDict([
    ('code', 'risk id'), ('domain', 'sahə (domen)'), ('framework', 'çərçivə istinadı'), ('designation', 'risk ssenarisi'),
    ('asset_id', 'aktiv id'), ('asset_value', 'aktivin dəyəri'), ('threat', 'təhdid (xülasə)'),
    ('weakness', 'uyğunsuzluq (zəiflik)'), ('it_event', 'it/təhlükəsizlik hadisəsi'), ('consequence', 'mümkün fəsad'),
    ('probability', 'ehtimal'), ('impact', 'təsir'), ('treatment_option', 'emal variantı'), ('treatment_method', 'emal üsulu'),
    ('executor_role', 'icraçı rol'), ('lifecycle_status', 'risk statusu'), ('cert_name', 'cert təhdid adı'),
    ('cert_id', 'cert təhdid id'), ('severity', 'uyğunsuzluğun ciddiliyi'), ('asset_name', 'aktiv adı'),
    ('incident_fact', 'riskin reallaşma'), ('incident_ref', 'insident id'), ('incident_playbook', 'insidentə cavab ssenarisi'),
    ('incident_plan', 'insidentə cavab üsulu'), ('risk_owner_role', 'risk sahibi'), ('last_review_date', 'son baxış'),
])
V25_RCSA_HEADERS = OrderedDict([
    ('risk', 'risk id'), ('control', 'nəzarət id'), ('title', 'nəzarət tədbiri'), ('policy_clause', 'siyasət'),
    ('min_requirements_clause', 'min. tələb'), ('control_type', 'nəzarət tipi'),
])
V25_CONTROL_TYPES = (('preventiv', Control.TYPE_PREVENTIVE), ('detektiv', Control.TYPE_DETECTIVE),
                     ('korrektiv', Control.TYPE_CORRECTIVE), ('kombin', Control.TYPE_COMBINED))
CONTROL_CODE_RE = re.compile(r'CTRL-\d{3}(\.\d+)?')


def _v25_treatment(text):
    t = _hnorm(text)
    for key, code in (('qarşı', Risk.TREATMENT_PREVENTION), ('azalt', Risk.TREATMENT_MITIGATION),
                      ('ötür', Risk.TREATMENT_TRANSFER), ('qəbul', Risk.TREATMENT_ACCEPTANCE)):
        if _hnorm(key) in t:
            return code
    return None


def _v25_find_header(ws, headers, required, scan_rows=6):
    """Başlıq sətrini (1-ci və ya 2-ci ...) tapır: {açar: sütun indeksi (0-dan)}, başlıq sətrinin nömrəsi."""
    for rn, row in enumerate(ws.iter_rows(min_row=1, max_row=scan_rows, values_only=True), start=1):
        norm = [_hnorm(v) for v in row]
        found = {}
        for key, prefix in headers.items():
            prefix = _hnorm(prefix)
            for i, h in enumerate(norm):
                if h and h.startswith(prefix) and i not in found.values():
                    found[key] = i
                    break
        if all(k in found for k in required):
            return found, rn
    return None, None


def _to_date(value):
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    text = _clean(value)
    for fmt in ('%Y-%m-%d', '%d.%m.%Y', '%d/%m/%Y'):
        try:
            return datetime.datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _v25_assets(wb):
    """«Aktivlər və Texnologiyalar» vərəqi: {AKTİV_ID: (ad, dəyər 1-5)}. Dəyər düsturla hesablandığı üçün (MAX(C,I,A)) özümüz çıxarırıq."""
    out = {}
    if V25_ASSETS not in wb.sheetnames:
        return out
    ws = wb[V25_ASSETS]
    start = None
    for rn, row in enumerate(ws.iter_rows(min_row=1, max_row=8, values_only=True), start=1):
        if row and _hnorm(row[0]) == 'aktiv id':
            start = rn + 1
            break
    if not start:
        return out
    for row in ws.iter_rows(min_row=start, values_only=True):
        code = _clean(row[0]).upper() if row else ''
        if not code or not code.startswith('AST'):
            continue
        cia = [_to_scale(v) for v in row[6:9]]
        value = _to_scale(row[9]) if len(row) > 9 else None
        value = value or (max([v for v in cia if v]) if any(cia) else None)
        out[code] = (_clean(row[1], 255), value)
    return out


def _v25_cert(wb):
    out = {}
    if V25_CERT in wb.sheetnames:
        for row in wb[V25_CERT].iter_rows(min_row=1, values_only=True):
            code = _clean(row[0]).upper() if row else ''
            if re.fullmatch(r'TH-\d+', code) and len(row) > 1:
                out[code] = _clean(row[1], 255)
    return out


def parse_v25(wb, org_id, scope, inventories, seen, controls_by_code, errors):
    """«Risklər reyestri» və «RCSA» vərəqlərini (v25 formatı) mövcud idxal strukturuna çevirir.

    Qaytarır: (risk_plans, control_plans, link_plans, kod->təyinat xəritəsi). Risk ID (R-001) həm fayldakı «Risklər reyestri»
    vərəqindən, həm də reyestrdə əvvəl yüklənmiş risklərdən (Risk.code) tapılır - ona görə «RCSA» vərəqi tək də yüklənə bilər.
    """
    def err(sheet, row, message):
        errors.append({'sheet': sheet, 'row': row, 'message': message})

    risk_plans, control_plans, link_plans = [], [], []
    code_to_designation = {r.code: r.designation for r in Risk.objects.filter(organization_id=org_id).exclude(code='')}
    method_by_code = {r.code: r.treatment_method for r in Risk.objects.filter(organization_id=org_id).exclude(code='')}
    file_codes = set()

    if V25_RISKS in wb.sheetnames:
        ws = wb[V25_RISKS]
        cols, hdr = _v25_find_header(ws, V25_RISK_HEADERS, ('code', 'designation', 'asset_id', 'probability', 'impact', 'treatment_option'))
        if not cols:
            err(V25_RISKS, 1, 'Başlıq sətri tanınmadı (Risk ID, Risk ssenarisi, Aktiv ID, Ehtimal, Təsir, Emal variantı sütunları lazımdır).')
        else:
            assets, certs = _v25_assets(wb), _v25_cert(wb)
            by_name = {i.product_name.casefold(): i for i in inventories.values()}
            missing_assets = {}
            for rn, row in enumerate(ws.iter_rows(min_row=hdr + 1, values_only=True), start=hdr + 1):
                if rn - hdr > MAX_ROWS:
                    err(V25_RISKS, rn, f'Vərəqdə ən çox {MAX_ROWS} sətir ola bilər.')
                    break
                get = lambda k: row[cols[k]] if k in cols and cols[k] < len(row) else None
                if all(v is None or str(v).strip() == '' for v in row):
                    continue
                before = len(errors)
                code = _clean(get('code'), 20).upper()
                designation = _clean(get('designation'), 255)
                if not re.fullmatch(r'R-\d{3,}', code):
                    err(V25_RISKS, rn, f'«Risk ID» R-001 formatında olmalıdır (daxil edilən: {code or "boş"}).')
                elif code in file_codes:
                    err(V25_RISKS, rn, f'Risk ID «{code}» faylda təkrarlanır.')
                if not designation:
                    err(V25_RISKS, rn, '«Risk ssenarisi» məcburidir.')
                elif designation.casefold() in seen:
                    err(V25_RISKS, rn, f'«{designation[:60]}…» ssenarisi faylda təkrarlanır.')
                file_codes.add(code)
                seen.add(designation.casefold())
                asset_id = _clean(get('asset_id')).upper()
                asset_name, asset_value = assets.get(asset_id, (_clean(get('asset_name')), None))
                value = _to_scale(get('asset_value')) or asset_value
                if value is None:
                    err(V25_RISKS, rn, f'«Aktivin dəyəri» tapılmadı (Aktiv ID: {asset_id or "boş"}; 1-5 aralığında olmalıdır).')
                prob, imp = _to_scale(get('probability')), _to_scale(get('impact'))
                if prob is None:
                    err(V25_RISKS, rn, f'«Ehtimal» 1-5 aralığında tam ədəd olmalıdır (daxil edilən: {_clean(get("probability")) or "boş"}).')
                if imp is None:
                    err(V25_RISKS, rn, f'«Təsir» 1-5 aralığında tam ədəd olmalıdır (daxil edilən: {_clean(get("impact")) or "boş"}).')
                treatment = _v25_treatment(get('treatment_option'))
                if not treatment:
                    err(V25_RISKS, rn, '«Emal variantı» tanınmadı: ' + ', '.join(l for _, l in Risk.TREATMENT_CHOICES) + '.')
                inv = inventories.get(asset_id) or (by_name.get(asset_name.casefold()) if asset_name else None)
                if not inv:
                    missing_assets.setdefault(asset_id or '(boş)', (rn, asset_name))
                last_review = get('last_review_date')
                if _clean(last_review) and not _to_date(last_review):
                    err(V25_RISKS, rn, '«Son baxış tarixi» tanınmadı (GGGG-AA-GG).')
                if len(errors) == before and inv:
                    cert_id = _clean(get('cert_id')).upper()
                    risk_plans.append((rn, dict(
                        code=code, designation=designation, asset_value=value, probability=prob, impact=imp,
                        treatment_option=treatment, inventory=inv,
                        standard_references=_clean(get('framework'), 4000),
                        domain=_clean(get('domain'), 120), threat=_clean(get('threat'), 4000),
                        weakness=_clean(get('weakness'), 4000), it_event=_clean(get('it_event'), 4000),
                        consequence=_clean(get('consequence'), 4000), treatment_method=_clean(get('treatment_method'), 4000),
                        executor_role=_clean(get('executor_role'), 255), lifecycle_status=_clean(get('lifecycle_status'), 60),
                        cert_id=cert_id[:10], cert_name=_clean(get('cert_name'), 255) or certs.get(cert_id, ''),
                        severity=_clean(get('severity'), 40), incident_fact=_clean(get('incident_fact'), 80),
                        incident_ref='' if _clean(get('incident_ref')) in ('—', '-') else _clean(get('incident_ref'), 100),
                        incident_playbook=_clean(get('incident_playbook'), 120), incident_plan=_clean(get('incident_plan'), 4000),
                        risk_owner_role=_clean(get('risk_owner_role'), 255), last_review_date=_to_date(last_review),
                    )))
                    code_to_designation[code] = designation
                    method_by_code[code] = _clean(get('treatment_method'), 4000)
            for asset_id, (rn, name) in missing_assets.items():
                err(V25_RISKS, rn, f'Aktiv «{asset_id}»{f" ({name})" if name else ""} inventarda tapılmadı - əvvəlcə inventara əlavə edin '
                                   '(inventar nömrəsi və ya məhsulun adı fayldakı Aktiv ID / Aktiv adı ilə üst-üstə düşməlidir).')

    if scope == 'all' and V25_RCSA in wb.sheetnames:
        ws = wb[V25_RCSA]
        cols, hdr = _v25_find_header(ws, V25_RCSA_HEADERS, ('risk', 'control'))
        if not cols:
            err(V25_RCSA, 1, 'Başlıq sətri tanınmadı («Risk ID» və «Nəzarət ID (Control ID)» sütunları lazımdır).')
        else:
            seen_titles, seen_codes_local, seen_links = set(), set(), set()
            for rn, row in enumerate(ws.iter_rows(min_row=hdr + 1, values_only=True), start=hdr + 1):
                if rn - hdr > MAX_ROWS:
                    err(V25_RCSA, rn, f'Vərəqdə ən çox {MAX_ROWS} sətir ola bilər.')
                    break
                get = lambda k: row[cols[k]] if k in cols and cols[k] < len(row) else None
                risk_code, ctrl_code = _clean(get('risk'), 20).upper(), _clean(get('control'), 20).upper()
                if not risk_code and not ctrl_code:
                    continue
                before = len(errors)
                if risk_code not in code_to_designation:
                    err(V25_RCSA, rn, f'Risk ID «{risk_code or "boş"}» nə «Risklər reyestri» vərəqində, nə də reyestrdə tapılmadı.')
                if not CONTROL_CODE_RE.fullmatch(ctrl_code):
                    err(V25_RCSA, rn, f'«Nəzarət ID» CTRL-005 və ya CTRL-005.1 formatında olmalıdır (daxil edilən: {ctrl_code or "boş"}).')
                ctype_raw = _hnorm(get('control_type'))
                ctype = next((c for k, c in V25_CONTROL_TYPES if ctype_raw.startswith(k)), None) if 'control_type' in cols else None
                if ctrl_code not in controls_by_code and ctrl_code not in seen_codes_local and not ctype:
                    err(V25_RCSA, rn, f'«Nəzarət tipi» tanınmadı (Preventiv, Detektiv, Korrektiv, Kombinə): {_clean(get("control_type")) or "boş"}.')
                if len(errors) != before:
                    continue
                if ctrl_code not in seen_codes_local and ctrl_code not in controls_by_code:
                    title = _clean(get('title'), 255) or _clean(method_by_code.get(risk_code), 255) or ctrl_code
                    if title.casefold() in seen_titles or any(c.title.casefold() == title.casefold() for c in controls_by_code.values()):
                        title = f'{title[:240]} [{ctrl_code}]'
                    seen_titles.add(title.casefold())
                    control_plans.append((rn, dict(
                        code=ctrl_code, title=title, control_type=ctype, automation=Control.AUTO_MANUAL, owner=None,
                        policy_clause=_clean(get('policy_clause'), 255), min_requirements_clause=_clean(get('min_requirements_clause'), 255),
                        doc_coverage='', test_methodology='', frequency=Control.FREQ_QUARTERLY,
                    )))
                    seen_codes_local.add(ctrl_code)
                key = (risk_code, ctrl_code)
                if key not in seen_links:
                    seen_links.add(key)
                    link_plans.append((rn, code_to_designation[risk_code], ctrl_code))
    return risk_plans, control_plans, link_plans


class ImportErrors(Exception):
    pass


def _clean(value, limit=None):
    if value is None:
        return ''
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value).replace('\x00', '').strip()
    text = re.sub(r'[\x01-\x08\x0b\x0c\x0e-\x1f]', '', text)
    return text[:limit] if limit else text


def _to_scale(value):
    """1..5 aralığında tam ədəd; digər hər şey (kəsr, 0, mənfi, mətn, boş) None."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value) if float(value).is_integer() and 1 <= int(value) <= 5 else None
    text = str(value).strip()
    return int(text) if re.fullmatch(r'[1-5]', text) else None


def _read_sheet(wb, name, columns, errors):
    if name not in wb.sheetnames:
        return []
    ws = wb[name]
    header = {}
    for idx, cell in enumerate(next(ws.iter_rows(min_row=1, max_row=1), ()), start=0):
        if cell.value is not None:
            header[_norm_header(cell.value)] = idx
    missing = [t for k, t, req, _ in columns if req and _norm_header(t) not in header]
    if missing:
        errors.append({'sheet': name, 'row': 1, 'message': 'Şablonun başlıqları dəyişdirilib və ya çatmır: ' + ', '.join(missing)})
        return []
    rows = []
    for rn, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        if rn - 1 > MAX_ROWS:
            errors.append({'sheet': name, 'row': rn, 'message': f'Vərəqdə ən çox {MAX_ROWS} sətir ola bilər.'})
            break
        rec = {}
        for key, title, _, _ in columns:
            i = header.get(_norm_header(title))
            rec[key] = row[i] if i is not None and i < len(row) else None
        if all(v is None or str(v).strip() == '' for v in rec.values()):
            continue
        rec['_row'] = rn
        rows.append(rec)
    return rows


def _check_file(upload):
    if not upload:
        raise ImportErrors([{'sheet': '', 'row': 0, 'message': 'Fayl seçilməyib.'}])
    name = (upload.name or '').lower()
    if not name.endswith('.xlsx'):
        raise ImportErrors([{'sheet': '', 'row': 0, 'message': 'Yalnız .xlsx formatı qəbul edilir.'}])
    if upload.size > MAX_FILE_BYTES:
        raise ImportErrors([{'sheet': '', 'row': 0, 'message': 'Fayl ölçüsü 5 MB-dan çox ola bilməz.'}])
    data = upload.read()
    if not data.startswith(b'PK\x03\x04'):
        raise ImportErrors([{'sheet': '', 'row': 0, 'message': 'Fayl düzgün .xlsx deyil.'}])
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = zf.namelist()
            if sum(i.file_size for i in zf.infolist()) > 200 * 1024 * 1024:   # zip-bomb qoruması
                raise ImportErrors([{'sheet': '', 'row': 0, 'message': 'Fayl həddindən artıq böyükdür.'}])
    except zipfile.BadZipFile:
        raise ImportErrors([{'sheet': '', 'row': 0, 'message': 'Fayl zədələnib.'}])
    if 'xl/workbook.xml' not in names:
        raise ImportErrors([{'sheet': '', 'row': 0, 'message': 'Fayl Excel iş kitabı deyil.'}])
    try:
        return load_workbook(io.BytesIO(data), data_only=True, read_only=False)
    except Exception:
        raise ImportErrors([{'sheet': '', 'row': 0, 'message': 'Excel faylını oxumaq mümkün olmadı.'}])


def import_workbook(user, upload, dry_run=True, scope='all'):
    """scope='all' (RCSA səhifəsi): risklər + nəzarətlər + əlaqələr; scope='risks' (Risk səhifəsi): yalnız risk vərəqləri."""
    org_id = user.organization_id
    if not org_id:
        raise ImportErrors([{'sheet': '', 'row': 0, 'message': 'İstifadəçinin qurumu təyin edilməyib.'}])
    wb = _check_file(upload)
    errors = []

    rcols = risk_columns()
    risk_rows = _read_sheet(wb, SHEET_RISKS, rcols, errors)
    control_rows = _read_sheet(wb, SHEET_CONTROLS, CONTROL_COLUMNS, errors) if scope == 'all' else []
    link_rows = _read_sheet(wb, SHEET_LINKS, LINK_COLUMNS, errors) if scope == 'all' else []
    known = (SHEET_RISKS, V25_RISKS) if scope == 'risks' else (SHEET_RISKS, SHEET_CONTROLS, SHEET_LINKS, V25_RISKS, V25_RCSA)
    if not any(n in wb.sheetnames for n in known):
        errors.append({'sheet': '', 'row': 0, 'message': (
            'Faylda «Risklər» və ya «Risklər reyestri» vərəqi tapılmadı.' if scope == 'risks' else
            'Faylda «Risklər», «Nəzarətlər», «Risk-Nəzarət» (şablon) və ya «Risklər reyestri», «RCSA» (reyestr faylı) vərəqləri tapılmadı.')})

    def err(sheet, row, message):
        errors.append({'sheet': sheet, 'row': row, 'message': message})

    # ---------- doğrulama ----------
    inventories = {i.inventory_number.upper(): i for i in Inventory.objects.all()}
    existing_risks = {r.designation.casefold(): r for r in Risk.objects.filter(organization_id=org_id)}
    users = {u.username.casefold(): u for u in User.objects.filter(organization_id=org_id, is_active=True)}
    controls_by_code = {c.code: c for c in Control.objects.filter(organization_id=org_id)}
    controls_by_title = {c.title.casefold(): c for c in Control.objects.filter(organization_id=org_id, is_active=True)}

    risk_plans, seen = [], set()
    for rec in risk_rows:
        row = rec['_row']
        designation = _clean(rec['designation'], 255)
        before = len(errors)
        if not designation:
            err(SHEET_RISKS, row, '«Təyinat» məcburidir.')
        elif designation.casefold() in seen:
            err(SHEET_RISKS, row, f'«{designation}» faylda təkrarlanır.')
        seen.add(designation.casefold())
        scales = {}
        for key, label in (('asset_value', 'Aktivin dəyəri'), ('probability', 'Ehtimal'), ('impact', 'Təsir')):
            v = _to_scale(rec[key])
            if v is None:
                err(SHEET_RISKS, row, f'«{label}» 1-5 aralığında tam ədəd olmalıdır (daxil edilən: {_clean(rec[key]) or "boş"}).')
            scales[key] = v
        treatment = TREATMENT_LABELS.get(_clean(rec['treatment_option'])) or (
            _clean(rec['treatment_option']) if _clean(rec['treatment_option']) in dict(Risk.TREATMENT_CHOICES) else None)
        if not treatment:
            err(SHEET_RISKS, row, '«Emal variantı» siyahıdan seçilməlidir: ' + ', '.join(TREATMENT_LABELS) + '.')
        inv_raw = _clean(rec['inventory'])
        inv = inventories.get(inv_raw.split('—')[0].split(' - ')[0].strip().upper()) if inv_raw else None
        if not inv:
            err(SHEET_RISKS, row, '«İnventar» tapılmadı - siyahıdan seçin (məs. IS0001 — Server).' if inv_raw else '«İnventar» məcburidir.')
        if len(errors) == before:
            fields = dict(
                designation=designation, legal_basis=_clean(rec.get('legal_basis'), 4000),
                asset_value=scales['asset_value'], probability=scales['probability'], impact=scales['impact'],
                treatment_option=treatment, residual_risk=_clean(rec.get('residual_risk'), 4000),
                update_frequency=_clean(rec.get('update_frequency'), 255),
                incident_notification_notes=_clean(rec.get('incident_notification_notes'), 4000),
                standard_references=_clean(rec.get('standard_references'), 4000), inventory=inv,
            )
            if show_framework():
                fields['international_framework'] = _clean(rec.get('international_framework'), 4000)
            risk_plans.append((row, fields))

    control_plans, seen_codes, seen_titles, new_codes = [], set(), set(), set(controls_by_code)
    pending_numbers = []
    for rec in control_rows:
        row = rec['_row']
        before = len(errors)
        title = _clean(rec['title'], 255)
        code = _clean(rec['code'], 20).upper()
        if not title:
            err(SHEET_CONTROLS, row, '«Nəzarətin adı» məcburidir.')
        if code and not re.fullmatch(r'CTRL-\d{3}(\.\d+)?', code):
            err(SHEET_CONTROLS, row, f'Control ID formatı CTRL-005 və ya CTRL-005.1 kimi olmalıdır (daxil edilən: {code}).')
        if code and code in seen_codes:
            err(SHEET_CONTROLS, row, f'Control ID «{code}» faylda təkrarlanır.')
        if title and title.casefold() in seen_titles:
            err(SHEET_CONTROLS, row, f'«{title}» nəzarəti faylda təkrarlanır.')
        seen_codes.add(code)
        seen_titles.add(title.casefold())
        ctype = TYPE_LABELS.get(_clean(rec['control_type']))
        if not ctype:
            err(SHEET_CONTROLS, row, '«Növ» siyahıdan seçilməlidir: ' + ', '.join(TYPE_LABELS) + '.')
        auto = AUTOMATION_LABELS.get(_clean(rec['automation']))
        if not auto:
            err(SHEET_CONTROLS, row, '«İcra xarakteri» siyahıdan seçilməlidir: ' + ', '.join(AUTOMATION_LABELS) + '.')
        freq_raw = _clean(rec['frequency'])
        freq = FREQUENCY_LABELS.get(freq_raw) if freq_raw else Control.FREQ_QUARTERLY
        if not freq:
            err(SHEET_CONTROLS, row, '«Yoxlama tezliyi» siyahıdan seçilməlidir: ' + ', '.join(FREQUENCY_LABELS) + '.')
        owner = None
        owner_raw = _clean(rec['owner'])
        if owner_raw:
            owner = users.get(owner_raw.casefold())
            if not owner:
                err(SHEET_CONTROLS, row, f'Nəzarət sahibi «{owner_raw}» qurumunuzda tapılmadı.')
        if len(errors) == before:
            control_plans.append((row, dict(
                code=code, title=title, control_type=ctype, automation=auto, owner=owner,
                policy_clause=_clean(rec['policy_clause'], 255), min_requirements_clause=_clean(rec['min_requirements_clause'], 255),
                doc_coverage=_clean(rec['doc_coverage'], 255), test_methodology=_clean(rec['test_methodology'], 4000), frequency=freq,
            )))

    v_risks, v_controls, v_links = parse_v25(wb, org_id, scope, inventories, seen, controls_by_code, errors)
    risk_plans += v_risks
    control_plans += v_controls

    sheet_risks = {f['designation'].casefold() for _, f in risk_plans}
    sheet_codes = {f['code'] for _, f in control_plans if f['code']}
    link_plans, seen_links = [], set()
    for rec in link_rows:
        row = rec['_row']
        risk_name, code = _clean(rec['risk'], 255), _clean(rec['control'], 20).upper()
        before = len(errors)
        if not risk_name:
            err(SHEET_LINKS, row, '«Risk» məcburidir.')
        elif risk_name.casefold() not in existing_risks and risk_name.casefold() not in sheet_risks:
            err(SHEET_LINKS, row, f'«{risk_name}» riski nə reyestrdə, nə də «Risklər» vərəqində tapılmadı.')
        if not code:
            err(SHEET_LINKS, row, '«Control ID» məcburidir.')
        elif code not in controls_by_code and code not in sheet_codes:
            err(SHEET_LINKS, row, f'«{code}» Control ID-si nə kataloqda, nə də «Nəzarətlər» vərəqində tapılmadı.')
        if len(errors) == before:
            key = (risk_name.casefold(), code)
            if key in seen_links:
                err(SHEET_LINKS, row, 'Bu əlaqə faylda təkrarlanır.')
            else:
                seen_links.add(key)
                link_plans.append((row, risk_name, code))

    link_plans += v_links

    if errors:
        raise ImportErrors(errors[:MAX_ERRORS] if len(errors) <= MAX_ERRORS else errors[:MAX_ERRORS] + [
            {'sheet': '', 'row': 0, 'message': f'Daha {len(errors) - MAX_ERRORS} xəta göstərilmir.'}])

    # ---------- yazma (atomik) ----------
    summary = {
        'risks': {'created': 0, 'updated': 0}, 'controls': {'created': 0, 'updated': 0}, 'links': {'created': 0, 'existing': 0},
    }
    with transaction.atomic():
        risk_by_name = dict(existing_risks)
        risk_by_code = {r.code: r for r in existing_risks.values() if r.code}
        for row, f in risk_plans:
            current = (risk_by_code.get(f.get('code')) if f.get('code') else None) or risk_by_name.get(f['designation'].casefold())
            if current:
                old = SimpleNamespace(**{k: getattr(current, k) for k in risk_services.TRACKED_FIELDS}, inventory_id=current.inventory_id, inventory=current.inventory)
                for k, v in f.items():
                    setattr(current, k, v)
                current.updated_by = user
                current.save()
                risk_services.log_updated(old, current, user)
                services.sync_risk_snapshot(current)
                risk_by_name[f['designation'].casefold()] = current
                summary['risks']['updated'] += 1
            else:
                current = Risk.objects.create(organization_id=org_id, created_by=user, updated_by=user, **f)
                risk_services.log_created(current, user)
                risk_by_name[f['designation'].casefold()] = current
                summary['risks']['created'] += 1
            if f.get('code'):
                risk_by_code[f['code']] = current

        taken = set(Control.objects.filter(organization_id=org_id).values_list('code', flat=True)) | sheet_codes
        counter = [max([int(m.group(1)) for c in taken if (m := re.match(r'^CTRL-(\d+)', c))] or [0])]

        def auto_code():
            counter[0] += 1
            return f'CTRL-{counter[0]:03d}'

        control_by_code = dict(controls_by_code)
        for row, f in control_plans:
            code = f.pop('code')
            existing = control_by_code.get(code) if code else controls_by_title.get(f['title'].casefold())
            if existing:
                old_owner = existing.owner_id
                for k, v in f.items():
                    setattr(existing, k, v)
                existing.is_active = True
                existing.save()
                if existing.owner_id != old_owner:
                    services.sync_control_owner(existing)
                control_by_code[existing.code] = existing
                summary['controls']['updated'] += 1
            else:
                code = code or auto_code()
                created = Control.objects.create(organization_id=org_id, code=code, **f)
                control_by_code[code] = created
                summary['controls']['created'] += 1

        for row, risk_name, code in link_plans:
            risk, control = risk_by_name[risk_name.casefold()], control_by_code[code]
            if not control.is_active:
                control.is_active = True
                control.save(update_fields=['is_active', 'updated_at'])
            _, created = RiskControl.objects.get_or_create(risk=risk, control=control, defaults={'created_by': user})
            if created:
                services.on_link_added(risk, control)
                summary['links']['created'] += 1
            else:
                summary['links']['existing'] += 1
        if dry_run:
            transaction.set_rollback(True)   # yalnız yoxlama: heç nə saxlanılmır
    return summary
