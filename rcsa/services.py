import hashlib
import logging
import zipfile
from collections import defaultdict
from datetime import date

from django.conf import settings
from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone
from django.utils.module_loading import import_string
from rest_framework import status
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError

from notifications.models import Notification
from notifications.services import notify, notify_many

from . import engine
from .models import (
    Campaign, Control, ControlAssessment, Evidence, RcsaSettings, RiskControl, RiskSnapshot,
)
from .permissions import RCSA_SUB_MODULE_CODE, RISK_MODULE_CODE, is_validator

logger = logging.getLogger('colored')

RCSA_LINK = '/risk/rcsa'
EVIDENCE_EXTENSIONS = ('pdf', 'png', 'jpg', 'jpeg', 'xlsx', 'docx', 'txt', 'csv', 'log')
EVIDENCE_MAX_BYTES = 25 * 1024 * 1024
MAX_EVIDENCE_PER_ASSESSMENT = 20


class Conflict(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_detail = 'Əməliyyat mövcud vəziyyətdə mümkün deyil.'
    default_code = 'conflict'


# --------------------------------------------------------------------------- #
#  Parametrlər / yardımçılar
# --------------------------------------------------------------------------- #

def get_thresholds(organization_id):
    cfg, _ = RcsaSettings.objects.get_or_create(organization_id=organization_id)
    return engine.Thresholds(
        critical_min=cfg.critical_min, high_min=cfg.high_min, medium_min=cfg.medium_min, low_min=cfg.low_min,
        credit_effective=cfg.credit_effective, credit_partial=cfg.credit_partial,
    )


def full_name(user):
    if not user:
        return ''
    return ' '.join(p for p in (user.firstname, user.lastname) if p) or user.username


def validators_of(organization_id):
    """Təşkilatın validatorları (Risk modulunun və ya RCSA alt-modulunun adminləri)."""
    from authentication.models import User
    return User.objects.filter(is_active=True, organization_id=organization_id).filter(
        Q(administered_modules__code=RISK_MODULE_CODE)
        | Q(administered_sub_modules__module__code=RISK_MODULE_CODE, administered_sub_modules__code=RCSA_SUB_MODULE_CODE)
    ).distinct()


def _notify(recipients, title, body=''):
    try:
        notify_many(recipients, title=title, body=body[:500], notification_type=Notification.TYPE_OTHER,
                    link=RCSA_LINK, related_app='rcsa')
    except Exception as exc:   # bildiriş xətası əsas əməliyyatı pozmamalıdır
        logger.error(f'RCSA bildirişi göndərilmədi: {exc}')


def ensure_open(campaign):
    if not campaign.is_open:
        raise Conflict('Arxivləşdirilmiş (bağlanmış) RCSA kampaniyası dəyişdirilə bilməz (Read-Only).')


# --------------------------------------------------------------------------- #
#  Hesablama (snapshot üzrə)
# --------------------------------------------------------------------------- #

def recompute_snapshot(snapshot, cfg=None):
    cfg = cfg or get_thresholds(snapshot.campaign.organization_id)
    controls = []
    qs = snapshot.assessments.annotate(ev_count=Count('evidences'))
    for a in qs:
        eff = engine.control_effectiveness(a.design, a.operating, a.ev_count, a.test_date, a.status == ControlAssessment.STATUS_APPROVED, a.test_method)
        controls.append((a.control_type, eff))

    expert = None
    if snapshot.expert_probability and snapshot.expert_impact and snapshot.expert_justification.strip():
        expert = (snapshot.expert_probability, snapshot.expert_impact, snapshot.expert_justification)

    res = engine.residual_risk(snapshot.asset_value, snapshot.probability, snapshot.impact, controls, cfg, expert)
    snapshot.natural_score = engine.natural_score(snapshot.asset_value, snapshot.probability, snapshot.impact)
    snapshot.natural_level = engine.level_for(snapshot.natural_score, cfg)
    snapshot.residual_probability = res['probability']
    snapshot.residual_impact = res['impact']
    snapshot.residual_score = res['score']
    snapshot.residual_level = res['level']
    snapshot.residual_mode = res['mode']
    snapshot.no_controls = res['no_controls']
    snapshot.save()
    return snapshot


def recompute_for_assessment(assessment):
    cfg = get_thresholds(assessment.campaign.organization_id)
    for snap in assessment.risk_snapshots.select_related('campaign'):
        recompute_snapshot(snap, cfg)


def assessment_effectiveness(assessment, evidence_count=None):
    if evidence_count is None:
        evidence_count = assessment.evidences.count()
    return engine.control_effectiveness(
        assessment.design, assessment.operating, evidence_count, assessment.test_date,
        assessment.status == ControlAssessment.STATUS_APPROVED, assessment.test_method,
    )


# --------------------------------------------------------------------------- #
#  Kampaniya
# --------------------------------------------------------------------------- #

def _ensure_assessment(campaign, control, snapshot):
    a, created = ControlAssessment.objects.get_or_create(
        campaign=campaign, control=control,
        defaults=dict(
            control_code=control.code, control_title=control.title, control_type=control.control_type,
            test_methodology=control.test_methodology, owner=control.owner, owner_name=full_name(control.owner),
        ),
    )
    snapshot.assessments.add(a)
    return a, created


def _new_snapshot(campaign, risk):
    return RiskSnapshot.objects.get_or_create(
        campaign=campaign, risk=risk,
        defaults=dict(
            risk_designation=risk.designation, asset_value=risk.asset_value,
            probability=risk.probability, impact=risk.impact,
        ),
    )


@transaction.atomic
def create_campaign(user, name, campaign_type, start_date=None, end_date=None, adhoc_reason=''):
    from risk.models import Risk
    org_id = user.organization_id
    name = (name or '').strip()
    if not name:
        raise ValidationError({'name': ['Kampaniyanın adı məcburidir.']})
    if Campaign.objects.filter(organization_id=org_id, name__iexact=name).exists():
        raise ValidationError({'name': ['Bu adda kampaniya artıq mövcuddur.']})
    if campaign_type not in dict(Campaign.TYPE_CHOICES):
        raise ValidationError({'campaign_type': ['Yanlış kampaniya növü.']})
    if campaign_type == Campaign.TYPE_ADHOC and not (adhoc_reason or '').strip():
        raise ValidationError({'adhoc_reason': ['Növbədənkənar kampaniya üçün səbəb məcburidir.']})
    start_date = start_date or timezone.localdate()
    if end_date and end_date < start_date:
        raise ValidationError({'end_date': ['Son tarix başlama tarixindən əvvəl ola bilməz.']})

    campaign = Campaign.objects.create(
        organization_id=org_id, name=name, campaign_type=campaign_type, adhoc_reason=adhoc_reason.strip(),
        start_date=start_date, end_date=end_date, created_by=user,
    )
    cfg = get_thresholds(org_id)
    owners = defaultdict(int)
    links = defaultdict(list)
    for rc in RiskControl.objects.filter(risk__organization_id=org_id, control__is_active=True).select_related('control', 'control__owner'):
        links[rc.risk_id].append(rc.control)

    for risk in Risk.objects.filter(organization_id=org_id):
        snap, _ = _new_snapshot(campaign, risk)
        for control in links.get(risk.id, []):
            a, created = _ensure_assessment(campaign, control, snap)
            if created and control.owner_id:
                owners[control.owner_id] += 1
        recompute_snapshot(snap, cfg)

    from authentication.models import User
    for owner in User.objects.filter(id__in=owners.keys()):
        _notify([owner], f'RCSA kampaniyası başladı: {campaign.name}',
                f'{owners[owner.id]} nəzarəti özünüqiymətləndirməlisiniz.')
    logger.info(f'RCSA kampaniyası yaradıldı: {campaign.name} ({user.username})')
    return campaign


@transaction.atomic
def close_campaign(user, campaign):
    ensure_open(campaign)
    if not is_validator(user) or user.organization_id != campaign.organization_id:
        raise PermissionDenied('Kampaniyanı yalnız İnfotəh validatoru bağlaya bilər.')
    cfg = get_thresholds(campaign.organization_id)
    for snap in campaign.risk_snapshots.all():
        recompute_snapshot(snap, cfg)
    campaign.status = Campaign.STATUS_CLOSED
    campaign.closed_by = user
    campaign.closed_at = timezone.now()
    campaign.save()
    return campaign


def on_risk_created(risk):
    """UAT-01: yeni risk -> açıq kampaniyada «Qiymətləndirilməyib / Test edilməyib» kartı + bildiriş."""
    if not risk.organization_id:
        return
    for campaign in Campaign.objects.filter(organization_id=risk.organization_id, status=Campaign.STATUS_OPEN):
        snap, created = _new_snapshot(campaign, risk)
        if created:
            recompute_snapshot(snap)
            recipients = list(validators_of(risk.organization_id))
            if risk.created_by_id:
                recipients.append(risk.created_by)
            _notify(recipients, f'Yeni risk RCSA kampaniyasına əlavə edildi: {risk.designation}',
                    f'«{campaign.name}» kampaniyasında nəzarətsiz risk kimi qiymətləndirmə gözləyir.')


def sync_risk_snapshot(risk):
    """Açıq kampaniyalarda riskin giriş göstəricilərini (A, E, T) cari reyestrlə sinxronlaşdırır."""
    for snap in RiskSnapshot.objects.filter(risk=risk, campaign__status=Campaign.STATUS_OPEN):
        snap.asset_value, snap.probability, snap.impact = risk.asset_value, risk.probability, risk.impact
        snap.risk_designation = risk.designation
        recompute_snapshot(snap)


def on_link_added(risk, control):
    for snap in RiskSnapshot.objects.filter(risk=risk, campaign__status=Campaign.STATUS_OPEN).select_related('campaign'):
        a, created = _ensure_assessment(snap.campaign, control, snap)
        if created and control.owner_id:
            _notify([control.owner], f'Yeni nəzarət qiymətləndirməsi: {control.code}',
                    f'«{snap.campaign.name}» kampaniyasında {control.title} nəzarətini qiymətləndirin.')
        recompute_snapshot(snap)


def on_link_removed(risk, control):
    for snap in RiskSnapshot.objects.filter(risk=risk, campaign__status=Campaign.STATUS_OPEN):
        for a in snap.assessments.filter(control=control):
            snap.assessments.remove(a)
            if not a.risk_snapshots.exists() and a.status == ControlAssessment.STATUS_PENDING and not a.evidences.exists():
                a.delete()
        recompute_snapshot(snap)


def sync_control_owner(control):
    ControlAssessment.objects.filter(
        control=control, campaign__status=Campaign.STATUS_OPEN, status__in=ControlAssessment.EDITABLE_STATUSES,
    ).update(owner=control.owner, owner_name=full_name(control.owner))


# --------------------------------------------------------------------------- #
#  Sübut faylları (TT 7: ağ siyahı, 25 MB, magic bytes, SHA-256, izolyasiya, AV interfeysi)
# --------------------------------------------------------------------------- #

_SIGNATURES = {
    'pdf': (b'%PDF-',),
    'png': (b'\x89PNG\r\n\x1a\n',),
    'jpg': (b'\xff\xd8\xff',),
    'jpeg': (b'\xff\xd8\xff',),
}
_CONTENT_TYPES = {
    'pdf': 'application/pdf', 'png': 'image/png', 'jpg': 'image/jpeg', 'jpeg': 'image/jpeg',
    'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    'docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    'txt': 'text/plain', 'csv': 'text/csv', 'log': 'text/plain',
}


def _extension(name):
    return name.rsplit('.', 1)[-1].lower() if '.' in name else ''


def validate_evidence_file(uploaded):
    name = (uploaded.name or '').replace('\\', '/').split('/')[-1]
    ext = _extension(name)
    if ext not in EVIDENCE_EXTENSIONS:
        raise ValidationError({'file': [f'Yalnız bu formatlar qəbul edilir: {", ".join(EVIDENCE_EXTENSIONS)}.']})
    if uploaded.size > EVIDENCE_MAX_BYTES:
        raise ValidationError({'file': ['Fayl ölçüsü 25 MB-dan çox ola bilməz.']})
    if uploaded.size == 0:
        raise ValidationError({'file': ['Fayl boşdur.']})

    uploaded.seek(0)
    head = uploaded.read(8192)
    uploaded.seek(0)
    mismatch = ValidationError({'file': ['Faylın məzmunu uzantısına uyğun deyil (fayl imzası yoxlaması).']})

    if ext in _SIGNATURES:
        if not any(head.startswith(sig) for sig in _SIGNATURES[ext]):
            raise mismatch
    elif ext in ('xlsx', 'docx'):
        if not head.startswith(b'PK\x03\x04'):
            raise mismatch
        try:
            with zipfile.ZipFile(uploaded) as zf:
                names = zf.namelist()
        except zipfile.BadZipFile:
            raise mismatch
        finally:
            uploaded.seek(0)
        marker = 'xl/' if ext == 'xlsx' else 'word/'
        if '[Content_Types].xml' not in names or not any(n.startswith(marker) for n in names):
            raise mismatch
    else:   # txt, csv, log - mətn faylı: binar/icra olunan məzmun olmamalıdır
        if b'\x00' in head or head[:2] == b'MZ' or head[:4] == b'\x7fELF':
            raise mismatch
    return name, ext


def _scan(uploaded):
    """Antivirus / ICAP interfeysi: settings.RCSA_AV_SCAN_HOOK = 'paket.modul.funksiya' (fayl obyekti qəbul edir, xəta atır)."""
    hook = getattr(settings, 'RCSA_AV_SCAN_HOOK', None)
    if not hook:
        return
    uploaded.seek(0)
    try:
        import_string(hook)(uploaded)
    except ValidationError:
        raise
    except Exception as exc:
        logger.error(f'Antivirus skanı xətası: {exc}')
        raise ValidationError({'file': ['Fayl təhlükəsizlik skanından keçmədi.']})
    finally:
        uploaded.seek(0)


def add_evidence(user, assessment, uploaded, valid_until=None):
    ensure_open(assessment.campaign)
    check_can_edit(user, assessment)
    if assessment.evidences.count() >= MAX_EVIDENCE_PER_ASSESSMENT:
        raise ValidationError({'file': [f'Bir nəzarətə ən çox {MAX_EVIDENCE_PER_ASSESSMENT} sübut faylı yüklənə bilər.']})
    name, ext = validate_evidence_file(uploaded)
    _scan(uploaded)

    sha = hashlib.sha256()
    uploaded.seek(0)
    for chunk in iter(lambda: uploaded.read(1024 * 1024), b''):
        sha.update(chunk)
    uploaded.seek(0)

    ev = Evidence(
        assessment=assessment, original_name=name[:255], size=uploaded.size, sha256=sha.hexdigest(),
        content_type=_CONTENT_TYPES.get(ext, 'application/octet-stream'), valid_until=valid_until, uploaded_by=user,
    )
    ev.file.save(name, uploaded, save=True)
    recompute_for_assessment(assessment)
    return ev


def remove_evidence(user, evidence):
    a = evidence.assessment
    ensure_open(a.campaign)
    check_can_edit(user, a)
    evidence.file.delete(save=False)
    evidence.delete()
    # sübut silindisə «Effektiv/Qismən» seçimi artıq əsaslandırılmır -> tam yoxlama submit zamanı da aparılır
    recompute_for_assessment(a)


# --------------------------------------------------------------------------- #
#  Qiymətləndirmə (1-ci xətt) və Validasiya (2-ci xətt)
# --------------------------------------------------------------------------- #

def check_can_edit(user, assessment):
    ensure_open(assessment.campaign)
    if assessment.owner_id != user.id:
        raise PermissionDenied('Nəzarəti yalnız nəzarət sahibi (1-ci xətt) qiymətləndirə bilər.')
    if assessment.status not in ControlAssessment.EDITABLE_STATUSES:
        raise Conflict('Bu qiymətləndirmə hazırda redaktə oluna bilməz (validasiya gözləyir və ya təsdiqlənib).')


def _check_evidence_rule(a, design, operating, test_date, methodology_confirmed, test_method=None):
    """UAT-02: «Effektiv»/«Qismən effektiv» seçilərkən sübut + test metodu + test tarixi + metodologiya təsdiqi məcburidir."""
    if operating not in (ControlAssessment.OP_EFFECTIVE, ControlAssessment.OP_PARTIAL):
        return
    test_method = a.test_method if test_method is None else test_method
    errors = []
    if not a.evidences.exists():
        errors.append('Təsdiqedici sübut faylı yüklənməlidir.')
    if test_method in ('', ControlAssessment.TEST_NONE):
        errors.append('Test metodu (yoxlama üsulu) seçilməlidir.')
    if not test_date:
        errors.append('Faktiki yoxlama tarixi daxil edilməlidir.')
    if not methodology_confirmed:
        errors.append('Test metodologiyası təsdiqlənməlidir.')
    if errors:
        raise ValidationError({'operating': errors})


def update_assessment(user, a, data):
    check_can_edit(user, a)
    design = data.get('design', a.design)
    operating = data.get('operating', a.operating)
    if design not in dict(ControlAssessment.DESIGN_CHOICES):
        raise ValidationError({'design': ['Yanlış dizayn qiyməti.']})
    if operating not in dict(ControlAssessment.OPERATING_CHOICES):
        raise ValidationError({'operating': ['Yanlış icra qiyməti.']})
    test_method = data.get('test_method', a.test_method)
    if test_method not in dict(ControlAssessment.TEST_METHOD_CHOICES):
        raise ValidationError({'test_method': ['Yanlış test metodu.']})

    test_date = data.get('test_date', a.test_date)
    if isinstance(test_date, str):
        try:
            test_date = date.fromisoformat(test_date) if test_date else None
        except ValueError:
            raise ValidationError({'test_date': ['Tarix YYYY-AA-GG formatında olmalıdır.']})
    if test_date and test_date > timezone.localdate():
        raise ValidationError({'test_date': ['Faktiki yoxlama tarixi gələcəkdə ola bilməz.']})
    confirmed = bool(data.get('methodology_confirmed', a.methodology_confirmed))

    _check_evidence_rule(a, design, operating, test_date, confirmed, test_method)

    a.design, a.operating, a.test_date, a.methodology_confirmed = design, operating, test_date, confirmed
    a.test_method = test_method
    if 'comment' in data:
        a.comment = (data.get('comment') or '')[:4000]
    if 'evidence_note' in data:
        a.evidence_note = (data.get('evidence_note') or '')[:4000]
    a.save()
    recompute_for_assessment(a)
    return a


@transaction.atomic
def submit_assessment(user, a):
    check_can_edit(user, a)
    if a.design == ControlAssessment.DESIGN_NOT_ASSESSED:
        raise ValidationError({'design': ['Dizayn qiymətləndirilməlidir.']})
    if a.operating in (ControlAssessment.OP_NOT_TESTED, ControlAssessment.OP_NOT_ASSESSED):
        raise ValidationError({'operating': ['İcra effektivliyi qiymətləndirilməlidir.']})
    _check_evidence_rule(a, a.design, a.operating, a.test_date, a.methodology_confirmed)

    a.status = ControlAssessment.STATUS_SUBMITTED
    a.submitted_by = user
    a.submitted_at = timezone.now()
    a.save()
    recompute_for_assessment(a)
    _notify(validators_of(a.campaign.organization_id), f'Validasiya gözləyir: {a.control_code}',
            f'{a.owner_name or full_name(user)} «{a.campaign.name}» kampaniyasında {a.control_title} nəzarətini göndərdi.')
    return a


DECISIONS = {
    'approve': ControlAssessment.STATUS_APPROVED,
    'challenge': ControlAssessment.STATUS_CHALLENGED,
    'reassess': ControlAssessment.STATUS_REASSESS,
}


@transaction.atomic
def validate_assessment(user, a, decision, comment=''):
    ensure_open(a.campaign)
    if not is_validator(user) or user.organization_id != a.campaign.organization_id:
        raise PermissionDenied('Validasiyanı yalnız İnfotəh validatoru (2-ci xətt) apara bilər.')
    # SoD: qiymətləndirməni hazırlayan / nəzarət sahibi öz qiymətləndirməsini təsdiqləyə bilməz
    if user.id in (a.owner_id, a.submitted_by_id):
        raise PermissionDenied('Vəzifələrin ayrılması: öz qiymətləndirməsinizi təsdiqləyə bilməzsiniz.')
    if a.status != ControlAssessment.STATUS_SUBMITTED:
        raise Conflict('Yalnız validasiya gözləyən qiymətləndirmə yoxlanıla bilər.')
    if decision not in DECISIONS:
        raise ValidationError({'decision': ['Qərar: approve, challenge və ya reassess olmalıdır.']})
    comment = (comment or '').strip()
    if decision != 'approve' and not comment:
        raise ValidationError({'comment': ['Etiraz / yenidən qiymətləndirmə üçün şərh məcburidir.']})
    if decision == 'approve':
        _check_evidence_rule(a, a.design, a.operating, a.test_date, a.methodology_confirmed)

    a.status = DECISIONS[decision]
    a.validator = user
    a.validated_at = timezone.now()
    a.validation_comment = comment[:4000]
    a.save()
    recompute_for_assessment(a)

    if decision != 'approve' and a.owner:
        label = 'Etiraz edildi (Challenge)' if decision == 'challenge' else 'Yenidən qiymətləndirilməlidir'
        _notify([a.owner], f'{label}: {a.control_code}', comment)
    return a


def set_expert_residual(user, snapshot, probability, impact, justification):
    ensure_open(snapshot.campaign)
    if not is_validator(user) or user.organization_id != snapshot.campaign.organization_id:
        raise PermissionDenied('Ekspert qiymətləndirməni yalnız İnfotəh validatoru daxil edə bilər.')
    if not (engine.is_valid_scale(probability) and engine.is_valid_scale(impact)):
        raise ValidationError({'probability': ['Ekspert ehtimal və təsir 1-5 arası tam ədəd olmalıdır.']})
    if not (justification or '').strip():
        raise ValidationError({'justification': ['Ekspert qiymətləndirmə üçün əsaslandırma qeydi məcburidir.']})
    snapshot.expert_probability, snapshot.expert_impact = probability, impact
    snapshot.expert_justification, snapshot.expert_by = justification.strip()[:4000], user
    recompute_snapshot(snapshot)
    return snapshot


def clear_expert_residual(user, snapshot):
    ensure_open(snapshot.campaign)
    if not is_validator(user) or user.organization_id != snapshot.campaign.organization_id:
        raise PermissionDenied('Ekspert qiymətləndirməni yalnız İnfotəh validatoru dəyişə bilər.')
    snapshot.expert_probability = snapshot.expert_impact = None
    snapshot.expert_justification, snapshot.expert_by = '', None
    recompute_snapshot(snapshot)
    return snapshot


# --------------------------------------------------------------------------- #
#  Nəzarət kataloqu
# --------------------------------------------------------------------------- #

def next_control_code(organization_id):
    import re
    nums = [
        int(m.group(1)) for code in Control.objects.filter(organization_id=organization_id).values_list('code', flat=True)
        if (m := re.match(r'^CTRL-(\d+)', code))
    ]
    return f'CTRL-{(max(nums) + 1) if nums else 1:03d}'


def set_control_risks(user, control, risk_ids):
    """Nəzarətin risklərini (M:N) verilən siyahı ilə əvəz edir və açıq kampaniyaları sinxronlaşdırır."""
    from risk.models import Risk
    risks = list(Risk.objects.filter(id__in=risk_ids, organization_id=control.organization_id))
    if len(risks) != len(set(risk_ids)):
        raise ValidationError({'risk_ids': ['Bəzi risklər tapılmadı və ya qurumunuza aid deyil.']})
    wanted = {r.id: r for r in risks}
    existing = {rc.risk_id: rc for rc in control.risk_links.select_related('risk')}
    with transaction.atomic():
        for rid, rc in existing.items():
            if rid not in wanted:
                risk = rc.risk
                rc.delete()
                on_link_removed(risk, control)
        for rid, risk in wanted.items():
            if rid not in existing:
                RiskControl.objects.create(risk=risk, control=control, created_by=user)
                on_link_added(risk, control)
