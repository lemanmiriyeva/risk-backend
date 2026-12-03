import logging

from django.db.models import Count, Q
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from authentication.models import User
from risk.models import Risk

from . import engine, excel, services
from .models import Campaign, Control, ControlAssessment, Evidence, RiskControl, RiskSnapshot
from .permissions import (
    RISK_MODULE_CODE, RCSA_SUB_MODULE_CODE, RcsaPermission, can_manage_catalog, can_view_all, is_validator,
    owns_any_control,
)
from .serializers import (
    ControlSerializer, assessment_dict, campaign_dict, campaign_metrics, snapshot_dict, user_short,
)

logger = logging.getLogger('colored')


class RcsaView(APIView):
    permission_classes = [RcsaPermission]
    module_code = RISK_MODULE_CODE
    sub_module_code = RCSA_SUB_MODULE_CODE

    def org_id(self, request):
        user = request.user
        if user.is_superuser:
            raw = request.query_params.get('organization')
            if raw and raw.isdigit():
                return int(raw)
        return user.organization_id

    def require_org(self, request):
        org_id = self.org_id(request)
        if not org_id:
            raise PermissionDenied('İstifadəçinin qurumu təyin edilməyib.')
        return org_id

    def require_catalog_admin(self, request):
        if not can_manage_catalog(request.user):
            raise PermissionDenied('Bu əməliyyat üçün İnfotəh validatoru (modul admini) səlahiyyəti lazımdır.')


class MeView(RcsaView):
    def get(self, request):
        from django.conf import settings
        user = request.user
        org_id = self.org_id(request)
        cfg = services.get_thresholds(org_id) if org_id else engine.Thresholds()
        return Response({
            'organization_id': org_id,
            'is_validator': is_validator(user),
            'can_manage_catalog': can_manage_catalog(user),
            'can_view_all': can_view_all(user),
            'owns_controls': owns_any_control(user),
            'thresholds': {
                'critical_min': cfg.critical_min, 'high_min': cfg.high_min, 'medium_min': cfg.medium_min, 'low_min': cfg.low_min,
            },
            'show_international_framework': bool(getattr(settings, 'RISK_SHOW_INTERNATIONAL_FRAMEWORK', False)),
        })


# --------------------------------------------------------------------------- #
#  Nəzarət kataloqu
# --------------------------------------------------------------------------- #

class ControlListView(RcsaView):
    def get(self, request):
        org_id = self.require_org(request)
        qs = Control.objects.filter(organization_id=org_id).select_related('owner').prefetch_related('risk_links')
        if not can_view_all(request.user):
            qs = qs.filter(owner=request.user)
        if request.query_params.get('active', '1') != 'all':
            qs = qs.filter(is_active=True)
        q = (request.query_params.get('search') or '').strip()
        if q:
            qs = qs.filter(Q(code__icontains=q) | Q(title__icontains=q))
        data = ControlSerializer(qs, many=True, context={'organization_id': org_id}).data
        return Response(data)

    def post(self, request):
        self.require_catalog_admin(request)
        org_id = self.require_org(request)
        ser = ControlSerializer(data=request.data, context={'organization_id': org_id})
        ser.is_valid(raise_exception=True)
        control = ser.save(organization_id=org_id)
        return Response(ControlSerializer(control, context={'organization_id': org_id}).data, status=status.HTTP_201_CREATED)


class ControlDetailView(RcsaView):
    def get_object(self, request, pk):
        org_id = self.require_org(request)
        control = get_object_or_404(Control.objects.select_related('owner').prefetch_related('risk_links'), pk=pk, organization_id=org_id)
        if not can_view_all(request.user) and control.owner_id != request.user.id:
            raise NotFound()
        return control, org_id

    def get(self, request, pk):
        control, org_id = self.get_object(request, pk)
        return Response(ControlSerializer(control, context={'organization_id': org_id}).data)

    def patch(self, request, pk):
        self.require_catalog_admin(request)
        control, org_id = self.get_object(request, pk)
        old_owner = control.owner_id
        ser = ControlSerializer(control, data=request.data, partial=True, context={'organization_id': org_id})
        ser.is_valid(raise_exception=True)
        control = ser.save()
        if control.owner_id != old_owner:
            services.sync_control_owner(control)
        return Response(ControlSerializer(control, context={'organization_id': org_id}).data)

    def delete(self, request, pk):
        """Yumşaq silinmə: nəzarət kataloqdan çıxarılır, tarixçə (arxiv) toxunulmaz qalır."""
        self.require_catalog_admin(request)
        control, _ = self.get_object(request, pk)
        control.is_active = False
        control.save(update_fields=['is_active', 'updated_at'])
        return Response(status=status.HTTP_204_NO_CONTENT)


class ControlRisksView(RcsaView):
    def put(self, request, pk):
        self.require_catalog_admin(request)
        org_id = self.require_org(request)
        control = get_object_or_404(Control, pk=pk, organization_id=org_id, is_active=True)
        ids = request.data.get('risk_ids')
        if not isinstance(ids, list) or any(not isinstance(i, int) or isinstance(i, bool) for i in ids):
            raise ValidationError({'risk_ids': ['Risk ID-lərinin siyahısı (tam ədədlər) göndərilməlidir.']})
        services.set_control_risks(request.user, control, ids)
        control = Control.objects.select_related('owner').prefetch_related('risk_links').get(pk=control.pk)
        return Response(ControlSerializer(control, context={'organization_id': org_id}).data)


class OwnerListView(RcsaView):
    """Nəzarət sahibi seçmək üçün qurum əməkdaşları (yalnız kataloq adminləri)."""

    def get(self, request):
        self.require_catalog_admin(request)
        org_id = self.require_org(request)
        users = (
            User.objects.filter(is_active=True, is_approved=True, organization_id=org_id)
            .select_related('role').order_by('lastname', 'firstname', 'username')[:2000]
        )
        return Response([
            {**user_short(u), 'role': u.role.title if u.role else ''} for u in users
        ])


class RiskListView(RcsaView):
    """Risk reyestrinin yüngül siyahısı (əlaqələndirmə üçün) + «Nəzarətsiz risk» bayrağı."""

    def get(self, request):
        if not can_view_all(request.user):
            raise PermissionDenied()
        org_id = self.require_org(request)
        cfg = services.get_thresholds(org_id)
        rows = []
        qs = Risk.objects.filter(organization_id=org_id).annotate(
            control_count=Count('control_links', filter=Q(control_links__control__is_active=True)),
        ).order_by('-risk_degree', 'designation')
        for r in qs:
            score = engine.natural_score(r.asset_value, r.probability, r.impact)
            level = engine.level_for(score, cfg)
            rows.append({
                'id': r.id, 'designation': r.designation, 'asset_value': r.asset_value, 'probability': r.probability,
                'impact': r.impact, 'natural_score': score, 'natural_level': level,
                'natural_level_display': engine.LEVEL_LABELS[level],
                'control_count': r.control_count, 'no_controls': r.control_count == 0,
            })
        return Response(rows)


# --------------------------------------------------------------------------- #
#  Kampaniyalar
# --------------------------------------------------------------------------- #

class CampaignListView(RcsaView):
    def get(self, request):
        org_id = self.require_org(request)
        qs = Campaign.objects.filter(organization_id=org_id).select_related('created_by')
        return Response([campaign_dict(c, campaign_metrics(c)) for c in qs])

    def post(self, request):
        if not is_validator(request.user):
            raise PermissionDenied('Kampaniyanı yalnız İnfotəh validatoru başlada bilər.')
        d = request.data
        from datetime import date

        def parse(value, field):
            if not value:
                return None
            try:
                return date.fromisoformat(value)
            except (TypeError, ValueError):
                raise ValidationError({field: ['Tarix YYYY-AA-GG formatında olmalıdır.']})

        campaign = services.create_campaign(
            request.user, d.get('name'), d.get('campaign_type') or Campaign.TYPE_QUARTERLY,
            parse(d.get('start_date'), 'start_date'), parse(d.get('end_date'), 'end_date'), d.get('adhoc_reason') or '',
        )
        return Response(campaign_dict(campaign, campaign_metrics(campaign)), status=status.HTTP_201_CREATED)


class CampaignMixin:
    def get_campaign(self, request, pk):
        org_id = self.require_org(request)
        return get_object_or_404(Campaign.objects.select_related('created_by'), pk=pk, organization_id=org_id)


class CampaignDetailView(CampaignMixin, RcsaView):
    def get(self, request, pk):
        c = self.get_campaign(request, pk)
        return Response(campaign_dict(c, campaign_metrics(c)))


class CampaignCloseView(CampaignMixin, RcsaView):
    def post(self, request, pk):
        c = services.close_campaign(request.user, self.get_campaign(request, pk))
        return Response(campaign_dict(c, campaign_metrics(c)))


class CampaignAssessmentsView(CampaignMixin, RcsaView):
    def get(self, request, pk):
        c = self.get_campaign(request, pk)
        user = request.user
        qs = c.assessments.select_related('owner', 'campaign').annotate(
            ev_count=Count('evidences', distinct=True), risk_count=Count('risk_snapshots', distinct=True),
        )
        if not can_view_all(user):
            qs = qs.filter(owner=user)
        elif request.query_params.get('mine') == '1':
            qs = qs.filter(owner=user)
        st = request.query_params.get('status')
        if st:
            qs = qs.filter(status=st)
        q = (request.query_params.get('search') or '').strip()
        if q:
            qs = qs.filter(Q(control_code__icontains=q) | Q(control_title__icontains=q))
        return Response([assessment_dict(a, user, ev_count=a.ev_count) for a in qs])


class CampaignRisksView(CampaignMixin, RcsaView):
    def get(self, request, pk):
        if not can_view_all(request.user):
            raise PermissionDenied()
        c = self.get_campaign(request, pk)
        qs = c.risk_snapshots.annotate(control_count=Count('assessments', distinct=True))
        return Response([snapshot_dict(s) for s in qs])


# --------------------------------------------------------------------------- #
#  Qiymətləndirmə
# --------------------------------------------------------------------------- #

class AssessmentMixin:
    def get_assessment(self, request, pk):
        org_id = self.require_org(request)
        a = get_object_or_404(
            ControlAssessment.objects.select_related('campaign', 'owner', 'validator', 'submitted_by'),
            pk=pk, campaign__organization_id=org_id,
        )
        if not can_view_all(request.user) and a.owner_id != request.user.id:
            raise NotFound()
        return a


class AssessmentDetailView(AssessmentMixin, RcsaView):
    def get(self, request, pk):
        return Response(assessment_dict(self.get_assessment(request, pk), request.user, detail=True))

    def patch(self, request, pk):
        a = services.update_assessment(request.user, self.get_assessment(request, pk), request.data)
        return Response(assessment_dict(a, request.user, detail=True))


class AssessmentSubmitView(AssessmentMixin, RcsaView):
    def post(self, request, pk):
        a = services.submit_assessment(request.user, self.get_assessment(request, pk))
        return Response(assessment_dict(a, request.user, detail=True))


class AssessmentValidateView(AssessmentMixin, RcsaView):
    def post(self, request, pk):
        a = services.validate_assessment(
            request.user, self.get_assessment(request, pk), request.data.get('decision'), request.data.get('comment'),
        )
        return Response(assessment_dict(a, request.user, detail=True))


class AssessmentEvidenceView(AssessmentMixin, RcsaView):
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def post(self, request, pk):
        a = self.get_assessment(request, pk)
        uploaded = request.FILES.get('file')
        if not uploaded:
            raise ValidationError({'file': ['Fayl seçilməyib.']})
        services.add_evidence(request.user, a, uploaded)
        return Response(assessment_dict(a, request.user, detail=True), status=status.HTTP_201_CREATED)


class EvidenceDetailView(RcsaView):
    def get_evidence(self, request, pk):
        org_id = self.require_org(request)
        ev = get_object_or_404(
            Evidence.objects.select_related('assessment', 'assessment__campaign'), pk=pk,
            assessment__campaign__organization_id=org_id,
        )
        if not can_view_all(request.user) and ev.assessment.owner_id != request.user.id:
            raise NotFound()
        return ev

    def delete(self, request, pk):
        ev = self.get_evidence(request, pk)
        a = ev.assessment
        services.remove_evidence(request.user, ev)
        return Response(assessment_dict(a, request.user, detail=True))


class EvidenceDownloadView(EvidenceDetailView):
    def get(self, request, pk):
        ev = self.get_evidence(request, pk)
        try:
            handle = ev.file.open('rb')
        except FileNotFoundError:
            raise Http404()
        resp = FileResponse(handle, as_attachment=True, filename=ev.original_name, content_type=ev.content_type or 'application/octet-stream')
        resp['X-Content-Type-Options'] = 'nosniff'
        resp['Content-Security-Policy'] = "default-src 'none'; sandbox"
        return resp


# --------------------------------------------------------------------------- #
#  Risk surəti: ekspert qalıq risk
# --------------------------------------------------------------------------- #

class ExcelTemplateView(RcsaView):
    def get(self, request):
        self.require_catalog_admin(request)
        org_id = self.require_org(request)
        content = excel.build_template(org_id, prefill=request.query_params.get('prefill') in ('1', 'true'))
        resp = HttpResponse(content, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        name = 'RCSA-sablon-dolu.xlsx' if request.query_params.get('prefill') in ('1', 'true') else 'RCSA-sablon.xlsx'
        resp['Content-Disposition'] = f'attachment; filename="{name}"'
        resp['X-Content-Type-Options'] = 'nosniff'
        return resp


class ExcelImportView(RcsaView):
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        self.require_catalog_admin(request)
        dry_run = str(request.data.get('dry_run', '1')).lower() not in ('0', 'false', 'no')
        try:
            summary = excel.import_workbook(request.user, request.FILES.get('file'), dry_run=dry_run)
        except excel.ImportErrors as exc:
            return Response({'ok': False, 'dry_run': dry_run, 'errors': exc.args[0]}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'ok': True, 'dry_run': dry_run, 'summary': summary, 'errors': []})


class SnapshotExpertView(RcsaView):
    def get_snapshot(self, request, pk):
        org_id = self.require_org(request)
        return get_object_or_404(RiskSnapshot.objects.select_related('campaign'), pk=pk, campaign__organization_id=org_id)

    def post(self, request, pk):
        snap = services.set_expert_residual(
            request.user, self.get_snapshot(request, pk),
            request.data.get('probability'), request.data.get('impact'), request.data.get('justification'),
        )
        return Response(snapshot_dict(snap))

    def delete(self, request, pk):
        return Response(snapshot_dict(services.clear_expert_residual(request.user, self.get_snapshot(request, pk))))
