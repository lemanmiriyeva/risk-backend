"""
RCSA - Risk və Nəzarətlərin Özünüqiymətləndirilməsi (TT-IT-ITİS-RCSA-2026-v1.0).

Məntiq:
  Risk Reyestri (risk.Risk)  -> master data (aktiv + təhdid)
  Control                    -> Nəzarət Kataloqu (Control Library), risklərlə M:N
  Campaign                   -> rüblük / illik / növbədənkənar RCSA dövrü (bağlananda Read-Only arxiv)
  ControlAssessment          -> 1-ci xəttin Dizayn / İcra qiyməti + sübut + 2-ci xəttin validasiyası
  RiskSnapshot               -> kampaniya başlayanda riskin anlıq surəti + hesablanmış Qalıq Risk
"""
import os

from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone

from core.models import TimestampsModel

class EvidenceStorage(FileSystemStorage):
    """
    Sübut faylları ictimai MEDIA qovluğundan KƏNARDA (settings.RCSA_EVIDENCE_ROOT, defolt: <layihə>/private_media)
    saxlanılır və yalnız icazə yoxlanan endpoint ilə verilir. Yer hər dəfə settings-dən oxunur (testlərdə dəyişdirilə bilir).
    """

    @property
    def base_location(self):
        return str(getattr(settings, 'RCSA_EVIDENCE_ROOT', settings.BASE_DIR / 'private_media'))

    @property
    def location(self):
        return os.path.abspath(self.base_location)

    def url(self, name):
        raise ValueError('Sübut faylları birbaşa URL ilə verilmir - icazə yoxlanan yükləmə endpointindən istifadə edin.')


evidence_storage = EvidenceStorage()


def get_evidence_storage():
    return evidence_storage


class RcsaSettings(TimestampsModel):
    """Qurum üzrə konfiqurasiya olunan risk səviyyəsi hədləri və nəzarət kreditləri (TT 4.5)."""
    organization = models.OneToOneField(
        'authentication.Organization', on_delete=models.CASCADE, related_name='rcsa_settings', verbose_name='Qurum',
    )
    critical_min = models.PositiveSmallIntegerField(default=64, verbose_name='Kritik (qırmızı) - minimum bal')
    high_min = models.PositiveSmallIntegerField(default=36, verbose_name='Yüksək (narıncı) - minimum bal')
    medium_min = models.PositiveSmallIntegerField(default=15, verbose_name='Orta (sarı) - minimum bal')
    low_min = models.PositiveSmallIntegerField(default=5, verbose_name='Aşağı (açıq yaşıl) - minimum bal')
    credit_effective = models.PositiveSmallIntegerField(
        default=2, verbose_name='«Effektiv» nəzarətin azaltma kreditı',
        help_text='Effektiv nəzarət ehtimalı (preventiv) və ya təsiri (detektiv/korrektiv) bu qədər bal azaldır.',
    )
    credit_partial = models.PositiveSmallIntegerField(default=1, verbose_name='«Qismən effektiv» nəzarətin azaltma kreditı')

    class Meta:
        verbose_name = 'RCSA parametrləri'
        verbose_name_plural = 'RCSA parametrləri'

    def __str__(self):
        return f'RCSA parametrləri - {self.organization}'


class Control(TimestampsModel):
    TYPE_PREVENTIVE = 'preventive'
    TYPE_DETECTIVE = 'detective'
    TYPE_CORRECTIVE = 'corrective'
    TYPE_COMBINED = 'combined'
    TYPE_CHOICES = [
        (TYPE_PREVENTIVE, 'Preventiv'), (TYPE_DETECTIVE, 'Detektiv'), (TYPE_CORRECTIVE, 'Korrektiv'),
        (TYPE_COMBINED, 'Kombinə edilmiş (Prev+Det+Korr)'),
    ]

    AUTO_AUTOMATED = 'automated'
    AUTO_SEMI = 'semi_automated'
    AUTO_MANUAL = 'manual'
    AUTOMATION_CHOICES = [
        (AUTO_AUTOMATED, 'Avtomatlaşdırılmış'), (AUTO_SEMI, 'Yarı-avtomatlaşdırılmış'), (AUTO_MANUAL, 'Manual'),
    ]

    FREQ_MONTHLY = 'monthly'
    FREQ_QUARTERLY = 'quarterly'
    FREQ_YEARLY = 'yearly'
    FREQUENCY_CHOICES = [(FREQ_MONTHLY, 'Aylıq'), (FREQ_QUARTERLY, 'Rüblük'), (FREQ_YEARLY, 'İllik')]

    organization = models.ForeignKey(
        'authentication.Organization', on_delete=models.PROTECT, related_name='rcsa_controls', verbose_name='Qurum',
    )
    code = models.CharField(max_length=20, verbose_name='Control ID')   # CTRL-005, CTRL-005.1
    title = models.CharField(max_length=255, verbose_name='Nəzarətin adı')
    control_type = models.CharField(max_length=12, choices=TYPE_CHOICES, verbose_name='Nəzarət növü')
    automation = models.CharField(max_length=16, choices=AUTOMATION_CHOICES, default=AUTO_MANUAL, verbose_name='İcra xarakteri')
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='owned_rcsa_controls', verbose_name='Nəzarət sahibi (1-ci xətt)',
    )
    policy_clause = models.CharField(max_length=255, blank=True, default='', verbose_name='Daxili siyasət bəndi')
    min_requirements_clause = models.CharField(max_length=255, blank=True, default='', verbose_name='Minimum tələblər bəndi')
    doc_coverage = models.CharField(max_length=255, blank=True, default='', verbose_name='Nəzəri sənəd əhatəsi')
    test_methodology = models.TextField(blank=True, default='', verbose_name='Test metodologiyası')
    frequency = models.CharField(max_length=10, choices=FREQUENCY_CHOICES, default=FREQ_QUARTERLY, verbose_name='Yoxlama tezliyi')
    is_active = models.BooleanField(default=True, verbose_name='Aktivdir')   # yumşaq silinmə

    risks = models.ManyToManyField('risk.Risk', through='RiskControl', related_name='rcsa_controls', blank=True)

    class Meta:
        ordering = ('code',)
        verbose_name = 'Nəzarət'
        verbose_name_plural = 'Nəzarət kataloqu'
        constraints = [models.UniqueConstraint(fields=['organization', 'code'], name='rcsa_control_unique_code_per_org')]

    def __str__(self):
        return f'{self.code} - {self.title}'


class RiskControl(models.Model):
    """Risk <-> Nəzarət M:N əlaqəsi (risk_control_map)."""
    risk = models.ForeignKey('risk.Risk', on_delete=models.CASCADE, related_name='control_links')
    control = models.ForeignKey(Control, on_delete=models.CASCADE, related_name='risk_links')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name = 'Risk-nəzarət əlaqəsi'
        verbose_name_plural = 'Risk-nəzarət əlaqələri'
        constraints = [models.UniqueConstraint(fields=['risk', 'control'], name='rcsa_unique_risk_control')]


class Campaign(TimestampsModel):
    TYPE_QUARTERLY = 'quarterly'
    TYPE_ANNUAL = 'annual'
    TYPE_ADHOC = 'adhoc'
    TYPE_CHOICES = [
        (TYPE_QUARTERLY, 'Rüblük özünüqiymətləndirmə'), (TYPE_ANNUAL, 'Tam illik RCSA dövrü'),
        (TYPE_ADHOC, 'Növbədənkənar / hadisə-əsaslı'),
    ]
    STATUS_OPEN = 'open'
    STATUS_CLOSED = 'closed'
    STATUS_CHOICES = [(STATUS_OPEN, 'Açıq'), (STATUS_CLOSED, 'Arxiv (Read-Only)')]

    organization = models.ForeignKey('authentication.Organization', on_delete=models.PROTECT, related_name='rcsa_campaigns')
    name = models.CharField(max_length=200, verbose_name='Kampaniyanın adı')   # məs. 2026-Q4
    campaign_type = models.CharField(max_length=10, choices=TYPE_CHOICES, default=TYPE_QUARTERLY)
    adhoc_reason = models.CharField(max_length=255, blank=True, default='', verbose_name='Növbədənkənar səbəb')
    start_date = models.DateField(default=timezone.localdate)
    end_date = models.DateField(null=True, blank=True, verbose_name='Son tarix')
    status = models.CharField(max_length=8, choices=STATUS_CHOICES, default=STATUS_OPEN, db_index=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+')
    closed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ('-start_date', '-id')
        verbose_name = 'RCSA kampaniyası'
        verbose_name_plural = 'RCSA kampaniyaları'

    def __str__(self):
        return self.name

    @property
    def is_open(self):
        return self.status == self.STATUS_OPEN


class ControlAssessment(TimestampsModel):
    DESIGN_NOT_ASSESSED = 'not_assessed'
    DESIGN_ADEQUATE = 'adequate'
    DESIGN_PARTIAL = 'partially_adequate'
    DESIGN_INADEQUATE = 'inadequate'
    DESIGN_CHOICES = [
        (DESIGN_NOT_ASSESSED, 'Qiymətləndirilməyib'), (DESIGN_ADEQUATE, 'Adekvat'),
        (DESIGN_PARTIAL, 'Qismən adekvat'), (DESIGN_INADEQUATE, 'Adekvat deyil'),
    ]
    TEST_NONE = 'none'
    TEST_INSPECTION = 'inspection'
    TEST_INQUIRY = 'inquiry'
    TEST_OBSERVATION = 'observation'
    TEST_REPERFORMANCE = 'reperformance'
    TEST_METHOD_CHOICES = [
        (TEST_NONE, 'Test edilməyib'), (TEST_INSPECTION, 'Sənəd yoxlaması (Inspection)'), (TEST_INQUIRY, 'Müsahibə (Inquiry)'),
        (TEST_OBSERVATION, 'Müşahidə (Observation)'), (TEST_REPERFORMANCE, 'Təkrar icra / Sınaq (Re-performance)'),
    ]
    OP_NOT_ASSESSED = 'not_assessed'
    OP_NOT_TESTED = 'not_tested'
    OP_EFFECTIVE = 'effective'
    OP_PARTIAL = 'partially_effective'
    OP_INEFFECTIVE = 'ineffective'
    OPERATING_CHOICES = [
        (OP_NOT_TESTED, 'Test edilməyib'), (OP_EFFECTIVE, 'Effektiv'),
        (OP_PARTIAL, 'Qismən effektiv'), (OP_INEFFECTIVE, 'Effektiv deyil'),
        (OP_NOT_ASSESSED, 'Qiymətləndirilməyib'),
    ]
    STATUS_PENDING = 'pending'
    STATUS_SUBMITTED = 'submitted'
    STATUS_APPROVED = 'approved'
    STATUS_CHALLENGED = 'challenged'
    STATUS_REASSESS = 'reassess'
    STATUS_CHOICES = [
        (STATUS_PENDING, 'Qiymətləndirmə gözləyir'), (STATUS_SUBMITTED, 'Validasiya gözləyir'),
        (STATUS_APPROVED, 'Təsdiqləndi'), (STATUS_CHALLENGED, 'Etiraz edildi (Challenge)'),
        (STATUS_REASSESS, 'Yenidən qiymətləndirilməlidir'),
    ]
    EDITABLE_STATUSES = (STATUS_PENDING, STATUS_CHALLENGED, STATUS_REASSESS)

    campaign = models.ForeignKey(Campaign, on_delete=models.CASCADE, related_name='assessments')
    control = models.ForeignKey(Control, on_delete=models.PROTECT, related_name='assessments')
    # Kampaniya başlayanda nəzarətin anlıq surəti (arxiv sonradan dəyişməsin deyə)
    control_code = models.CharField(max_length=20)
    control_title = models.CharField(max_length=255)
    control_type = models.CharField(max_length=12, choices=Control.TYPE_CHOICES)
    test_methodology = models.TextField(blank=True, default='')
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='rcsa_assessments')
    owner_name = models.CharField(max_length=255, blank=True, default='')

    design = models.CharField(max_length=20, choices=DESIGN_CHOICES, default=DESIGN_NOT_ASSESSED)
    operating = models.CharField(max_length=20, choices=OPERATING_CHOICES, default=OP_NOT_TESTED)
    test_method = models.CharField(max_length=14, choices=TEST_METHOD_CHOICES, default=TEST_NONE, verbose_name='Test metodu (yoxlama üsulu)')
    evidence_note = models.TextField(blank=True, default='', verbose_name='Sübut istinadı / cari vəziyyət qeydi')
    test_date = models.DateField(null=True, blank=True, verbose_name='Faktiki yoxlama tarixi')
    methodology_confirmed = models.BooleanField(default=False, verbose_name='Test metodologiyası təsdiqlənib')
    comment = models.TextField(blank=True, default='')

    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True)
    submitted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    submitted_at = models.DateTimeField(null=True, blank=True)
    validator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    validated_at = models.DateTimeField(null=True, blank=True)
    validation_comment = models.TextField(blank=True, default='')

    class Meta:
        ordering = ('control_code',)
        verbose_name = 'Nəzarət qiymətləndirməsi'
        verbose_name_plural = 'Nəzarət qiymətləndirmələri'
        constraints = [models.UniqueConstraint(fields=['campaign', 'control'], name='rcsa_unique_assessment_per_campaign')]

    def __str__(self):
        return f'{self.campaign} / {self.control_code}'


def evidence_upload_path(instance, filename):
    # Orijinal ad yalnız metadata kimi saxlanılır; diskdə təsadüfi ad (path traversal / icra olunma riski yoxdur)
    import uuid
    now = timezone.now()
    ext = ''.join(ch for ch in filename.rsplit('.', 1)[-1].lower() if ch.isalnum())[:5] if '.' in filename else 'bin'
    return f'rcsa/{now:%Y/%m}/{uuid.uuid4().hex}.{ext}'


class Evidence(models.Model):
    assessment = models.ForeignKey(ControlAssessment, on_delete=models.CASCADE, related_name='evidences')
    file = models.FileField(upload_to=evidence_upload_path, storage=get_evidence_storage, max_length=300)
    original_name = models.CharField(max_length=255)
    size = models.PositiveIntegerField(default=0)
    content_type = models.CharField(max_length=100, blank=True, default='')
    sha256 = models.CharField(max_length=64)
    valid_until = models.DateField(null=True, blank=True, verbose_name='Qüvvədəolma müddəti')
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+')
    uploaded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ('uploaded_at', 'id')
        verbose_name = 'Sübut faylı'
        verbose_name_plural = 'Sübut faylları'

    def __str__(self):
        return self.original_name


class RiskSnapshot(TimestampsModel):
    """Kampaniya üzrə riskin anlıq surəti + Təbii və Faktiki Qalıq Risk (residual_risk_snapshots)."""
    MODE_NONE = 'none'
    MODE_COMPUTED = 'computed'
    MODE_EXPERT = 'expert'

    campaign = models.ForeignKey(Campaign, on_delete=models.CASCADE, related_name='risk_snapshots')
    risk = models.ForeignKey('risk.Risk', on_delete=models.SET_NULL, null=True, related_name='rcsa_snapshots')
    risk_designation = models.CharField(max_length=255)
    asset_value = models.PositiveSmallIntegerField()
    probability = models.PositiveSmallIntegerField()
    impact = models.PositiveSmallIntegerField()
    natural_score = models.PositiveSmallIntegerField(default=0)
    natural_level = models.CharField(max_length=10, default='very_low')

    residual_probability = models.PositiveSmallIntegerField(null=True, blank=True)
    residual_impact = models.PositiveSmallIntegerField(null=True, blank=True)
    residual_score = models.PositiveSmallIntegerField(null=True, blank=True)
    residual_level = models.CharField(max_length=10, blank=True, default='')
    residual_mode = models.CharField(max_length=10, default=MODE_NONE)
    no_controls = models.BooleanField(default=True)

    expert_probability = models.PositiveSmallIntegerField(null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(5)])
    expert_impact = models.PositiveSmallIntegerField(null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(5)])
    expert_justification = models.TextField(blank=True, default='')
    expert_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')

    assessments = models.ManyToManyField(ControlAssessment, related_name='risk_snapshots', blank=True)

    class Meta:
        ordering = ('-natural_score', 'risk_designation')
        verbose_name = 'Risk surəti (kampaniya)'
        verbose_name_plural = 'Risk surətləri (kampaniya)'
        constraints = [models.UniqueConstraint(fields=['campaign', 'risk'], name='rcsa_unique_snapshot_per_campaign')]

    def __str__(self):
        return f'{self.campaign} / {self.risk_designation}'
