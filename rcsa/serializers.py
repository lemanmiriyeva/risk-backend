import re

from rest_framework import serializers

from authentication.models import User
from . import engine
from .models import Campaign, Control, ControlAssessment, Evidence, RiskSnapshot
from . import services

CODE_RE = re.compile(r'^CTRL-\d{3}(\.\d+)?$')


def user_short(user):
    if not user:
        return None
    return {'id': user.id, 'full_name': services.full_name(user), 'username': user.username}


class ControlSerializer(serializers.ModelSerializer):
    owner = serializers.PrimaryKeyRelatedField(queryset=User.objects.filter(is_active=True), allow_null=True, required=False)
    owner_display = serializers.SerializerMethodField()
    risk_ids = serializers.SerializerMethodField()
    control_type_display = serializers.CharField(source='get_control_type_display', read_only=True)
    automation_display = serializers.CharField(source='get_automation_display', read_only=True)
    frequency_display = serializers.CharField(source='get_frequency_display', read_only=True)
    code = serializers.CharField(required=False, allow_blank=True, max_length=20)

    class Meta:
        model = Control
        fields = (
            'id', 'code', 'title', 'control_type', 'control_type_display', 'automation', 'automation_display',
            'owner', 'owner_display', 'policy_clause', 'min_requirements_clause', 'doc_coverage', 'test_methodology',
            'frequency', 'frequency_display', 'is_active', 'risk_ids', 'created_at', 'updated_at',
        )
        read_only_fields = ('created_at', 'updated_at')

    def get_owner_display(self, obj):
        return services.full_name(obj.owner) if obj.owner_id else ''

    def get_risk_ids(self, obj):
        return [rc.risk_id for rc in obj.risk_links.all()]

    def validate_owner(self, owner):
        org_id = self.context['organization_id']
        if owner and owner.organization_id != org_id:
            raise serializers.ValidationError('Nəzarət sahibi eyni qurumun əməkdaşı olmalıdır.')
        return owner

    def validate_title(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError('Ad məcburidir.')
        return value

    def validate(self, attrs):
        org_id = self.context['organization_id']
        code = (attrs.get('code') or '').strip().upper() if 'code' in attrs else None
        if self.instance is None:
            code = code or services.next_control_code(org_id)
        elif code is not None and code == '':
            code = self.instance.code
        if code is not None:
            if not CODE_RE.match(code):
                raise serializers.ValidationError({'code': ['Control ID formatı CTRL-005 və ya CTRL-005.1 kimi olmalıdır.']})
            clash = Control.objects.filter(organization_id=org_id, code=code)
            if self.instance:
                clash = clash.exclude(pk=self.instance.pk)
            if clash.exists():
                raise serializers.ValidationError({'code': ['Bu Control ID artıq mövcuddur.']})
            attrs['code'] = code
        return attrs


def evidence_dict(ev):
    return {
        'id': ev.id, 'name': ev.original_name, 'size': ev.size, 'content_type': ev.content_type, 'sha256': ev.sha256,
        'valid_until': ev.valid_until, 'uploaded_at': ev.uploaded_at, 'uploaded_by': user_short(ev.uploaded_by),
        'download_url': f'rcsa/evidence/{ev.id}/download/',
    }


def assessment_dict(a, user, detail=False, ev_count=None):
    ev_count = a.evidences.count() if ev_count is None else ev_count
    eff = engine.control_effectiveness(
        a.design, a.operating, ev_count, a.test_date, a.status == ControlAssessment.STATUS_APPROVED, a.test_method,
    )
    editable = a.campaign.is_open and a.owner_id == user.id and a.status in ControlAssessment.EDITABLE_STATUSES
    data = {
        'id': a.id, 'campaign': a.campaign_id, 'control': a.control_id,
        'control_code': a.control_code, 'control_title': a.control_title,
        'control_type': a.control_type, 'control_type_display': dict(Control.TYPE_CHOICES).get(a.control_type, ''),
        'owner': user_short(a.owner), 'owner_name': a.owner_name,
        'design': a.design, 'design_display': a.get_design_display(),
        'operating': a.operating, 'operating_display': a.get_operating_display(),
        'test_method': a.test_method, 'test_method_display': a.get_test_method_display(),
        'test_date': a.test_date, 'methodology_confirmed': a.methodology_confirmed,
        'status': a.status, 'status_display': a.get_status_display(),
        'effectiveness': eff, 'effectiveness_display': engine.EFFECTIVENESS_LABELS[eff],
        'evidence_count': ev_count, 'submitted_at': a.submitted_at, 'validated_at': a.validated_at,
        'risk_count': getattr(a, 'risk_count', None),
        'can_edit': editable,
        'can_validate': bool(
            a.campaign.is_open and a.status == ControlAssessment.STATUS_SUBMITTED and services.is_validator(user)
            and user.organization_id == a.campaign.organization_id and user.id not in (a.owner_id, a.submitted_by_id)
        ),
    }
    if detail:
        data.update({
            'comment': a.comment, 'evidence_note': a.evidence_note, 'test_methodology': a.test_methodology,
            'validation_comment': a.validation_comment, 'validator': user_short(a.validator),
            'submitted_by': user_short(a.submitted_by),
            'evidences': [evidence_dict(e) for e in a.evidences.select_related('uploaded_by')],
            'risks': [{'id': s.risk_id, 'designation': s.risk_designation} for s in a.risk_snapshots.all()],
        })
    return data


def snapshot_dict(s):
    return {
        'id': s.id, 'risk': s.risk_id, 'designation': s.risk_designation,
        'asset_value': s.asset_value, 'probability': s.probability, 'impact': s.impact,
        'natural_score': s.natural_score, 'natural_level': s.natural_level,
        'natural_level_display': engine.LEVEL_LABELS.get(s.natural_level, ''),
        'residual_probability': s.residual_probability, 'residual_impact': s.residual_impact,
        'residual_score': s.residual_score, 'residual_level': s.residual_level,
        'residual_level_display': engine.LEVEL_LABELS.get(s.residual_level, ''),
        'residual_mode': s.residual_mode, 'no_controls': s.no_controls,
        'priority': engine.PRIORITY_LABELS.get(s.residual_level, ''), 'sla_days': engine.SLA_DAYS.get(s.residual_level),
        'acceptance_authority': engine.ACCEPTANCE_AUTHORITY.get(s.residual_level, ''),
        'expert_probability': s.expert_probability, 'expert_impact': s.expert_impact,
        'expert_justification': s.expert_justification,
        'control_count': getattr(s, 'control_count', None),
    }


def campaign_dict(c, metrics=None):
    data = {
        'id': c.id, 'name': c.name, 'campaign_type': c.campaign_type, 'campaign_type_display': c.get_campaign_type_display(),
        'adhoc_reason': c.adhoc_reason, 'start_date': c.start_date, 'end_date': c.end_date,
        'status': c.status, 'status_display': c.get_status_display(), 'is_open': c.is_open,
        'created_by': user_short(c.created_by), 'created_at': c.created_at, 'closed_at': c.closed_at,
    }
    if metrics is not None:
        data['metrics'] = metrics
    return data


def campaign_metrics(campaign):
    """TT 4.8 (c): 3 ayrı RCSA yetkinlik metriki."""
    from django.db.models import Count
    total = assessed = tested = validated = 0
    status_counts = {k: 0 for k, _ in ControlAssessment.STATUS_CHOICES}
    for a in campaign.assessments.annotate(ev=Count('evidences')):
        total += 1
        status_counts[a.status] += 1
        if a.design != 'not_assessed' and a.operating not in ('not_tested', 'not_assessed'):
            assessed += 1
        if a.operating in ('effective', 'partially_effective') and a.ev > 0 and a.test_date:
            tested += 1
            if a.status == ControlAssessment.STATUS_APPROVED:
                validated += 1
    pct = lambda n: round(n * 100 / total, 1) if total else 0
    snaps = campaign.risk_snapshots
    return {
        'total_controls': total, 'status_counts': status_counts,
        'assessed_pct': pct(assessed), 'tested_pct': pct(tested), 'validated_pct': pct(validated),
        'risk_count': snaps.count(), 'unmitigated_risks': snaps.filter(no_controls=True).count(),
    }
