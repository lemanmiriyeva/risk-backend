import datetime
import shutil
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient, APITestCase

from authentication.models import Organization, User
from core.models import Module, SubModule
from inventory.models import Inventory
from notifications.models import Notification
from risk.models import Risk

from . import engine
from .models import Campaign, Control, ControlAssessment, Evidence, RiskSnapshot

PDF = b'%PDF-1.4\n1 0 obj\n<<>>\nendobj\n'
TMP = tempfile.mkdtemp(prefix='rcsa-test-')


def make_user(username, org=None, **extra):
    return User.objects.create_user(
        username=username, email=f'{username}@example.az', password='x', firstname=username.title(), lastname='Test',
        organization=org, two_fa_confirmed=True, is_approved=True, **extra,
    )


@override_settings(RCSA_EVIDENCE_ROOT=TMP)
class RcsaBase(APITestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TMP, ignore_errors=True)

    @classmethod
    def setUpTestData(cls):
        call_command('seed_modules')
        Module.objects.filter(code='risk').update(is_public=True)
        cls.org = Organization.objects.create(title='A')
        cls.other_org = Organization.objects.create(title='B')
        cls.validator = make_user('validator', cls.org)
        cls.validator2 = make_user('validator2', cls.org)
        cls.owner1 = make_user('owner1', cls.org)
        cls.owner2 = make_user('owner2', cls.org)
        cls.plain = make_user('plain', cls.org)
        cls.superuser = make_user('root', cls.org, is_superuser=True)
        cls.org_admin = make_user('orgadmin', cls.org, is_org_admin=True)
        cls.foreign_validator = make_user('fvalidator', cls.other_org)
        sub = SubModule.objects.get(module__code='risk', code='rcsa')
        sub.admin_users.add(cls.validator, cls.validator2, cls.foreign_validator)
        cls.inv = Inventory.objects.create(product_name='Server', owner_type='aparat')
        cls.risk = cls.new_risk('R1 - Giriş', 5, 4, 4)   # təbii 80 (kritik)

    @classmethod
    def new_risk(cls, designation, a, e, t, org=None, creator=None):
        return Risk.objects.create(
            designation=designation, asset_value=a, probability=e, impact=t, treatment_option='mitigation',
            inventory=cls.inv, organization=org or cls.org, created_by=creator or cls.validator,
        )

    @classmethod
    def new_control(cls, code, ctype, owner, org=None, risks=()):
        c = Control.objects.create(
            organization=org or cls.org, code=code, title=f'Nəzarət {code}', control_type=ctype, owner=owner,
            test_methodology='Konfiqurasiya yoxlanılır',
        )
        for r in risks:
            c.risk_links.create(risk=r)
        return c

    def api(self, user):
        c = APIClient()
        c.force_authenticate(user)
        return c

    def start_campaign(self, name='2026-Q4', user=None, **extra):
        res = self.api(user or self.validator).post('/api/rcsa/campaigns/', {'name': name, 'campaign_type': 'quarterly', **extra}, format='json')
        self.assertEqual(res.status_code, 201, res.content)
        return Campaign.objects.get(pk=res.json()['id'])

    def upload(self, user, assessment, name='sübut.pdf', content=PDF):
        return self.api(user).post(
            f'/api/rcsa/assessments/{assessment.id}/evidence/', {'file': SimpleUploadedFile(name, content)}, format='multipart',
        )

    def fill(self, user, a, design='adequate', operating='effective', test_date=None, confirmed=True, method='inspection'):
        return self.api(user).patch(f'/api/rcsa/assessments/{a.id}/', {
            'design': design, 'operating': operating, 'test_date': (test_date or timezone.localdate()).isoformat(),
            'methodology_confirmed': confirmed, 'test_method': method,
        }, format='json')

    def complete(self, user, a, **kw):
        """Sübut yüklə -> doldur -> göndər."""
        self.assertEqual(self.upload(user, a).status_code, 201)
        self.assertEqual(self.fill(user, a, **kw).status_code, 200)
        res = self.api(user).post(f'/api/rcsa/assessments/{a.id}/submit/')
        self.assertEqual(res.status_code, 200, res.content)

    def validate(self, user, a, decision='approve', comment=''):
        return self.api(user).post(f'/api/rcsa/assessments/{a.id}/validate/', {'decision': decision, 'comment': comment}, format='json')


class CatalogTests(RcsaBase):
    def test_validator_creates_controls_with_auto_codes(self):
        d = {'title': 'MFA', 'control_type': 'preventive', 'automation': 'automated', 'owner': self.owner1.id}
        r1 = self.api(self.validator).post('/api/rcsa/controls/', d, format='json')
        r2 = self.api(self.validator).post('/api/rcsa/controls/', {**d, 'title': 'PAM'}, format='json')
        self.assertEqual((r1.status_code, r2.status_code), (201, 201), r1.content)
        self.assertEqual((r1.json()['code'], r2.json()['code']), ('CTRL-001', 'CTRL-002'))

    def test_code_format_and_uniqueness(self):
        d = {'title': 'MFA', 'control_type': 'preventive'}
        ok = self.api(self.validator).post('/api/rcsa/controls/', {**d, 'code': 'ctrl-005.1'}, format='json')
        self.assertEqual((ok.status_code, ok.json()['code']), (201, 'CTRL-005.1'))
        for bad in ('CTRL-5', 'X-001', 'CTRL-005.1'):
            self.assertEqual(self.api(self.validator).post('/api/rcsa/controls/', {**d, 'code': bad}, format='json').status_code, 400, bad)

    def test_owner_must_be_from_same_org(self):
        res = self.api(self.validator).post('/api/rcsa/controls/', {
            'title': 'X', 'control_type': 'detective', 'owner': self.foreign_validator.id}, format='json')
        self.assertEqual(res.status_code, 400)

    def test_only_catalog_admin_can_write(self):
        d = {'title': 'X', 'control_type': 'detective'}
        self.assertEqual(self.api(self.plain).post('/api/rcsa/controls/', d, format='json').status_code, 403)
        self.assertEqual(self.api(self.owner1).post('/api/rcsa/controls/', d, format='json').status_code, 403)
        self.assertEqual(self.api(self.org_admin).post('/api/rcsa/controls/', d, format='json').status_code, 403)
        self.assertEqual(self.api(self.superuser).post('/api/rcsa/controls/', d, format='json').status_code, 201)

    def test_owner_sees_only_own_controls(self):
        mine = self.new_control('CTRL-001', 'preventive', self.owner1)
        self.new_control('CTRL-002', 'detective', self.owner2)
        ids = [c['id'] for c in self.api(self.owner1).get('/api/rcsa/controls/').json()]
        self.assertEqual(ids, [mine.id])
        self.assertEqual(len(self.api(self.validator).get('/api/rcsa/controls/').json()), 2)
        self.assertEqual(self.api(self.owner1).get(f'/api/rcsa/controls/{Control.objects.get(code="CTRL-002").id}/').status_code, 404)

    def test_org_isolation(self):
        self.new_control('CTRL-001', 'preventive', self.owner1)
        self.assertEqual(self.api(self.foreign_validator).get('/api/rcsa/controls/').json(), [])

    def test_soft_delete(self):
        c = self.new_control('CTRL-001', 'preventive', self.owner1)
        self.assertEqual(self.api(self.validator).delete(f'/api/rcsa/controls/{c.id}/').status_code, 204)
        c.refresh_from_db()
        self.assertFalse(c.is_active)
        self.assertEqual(self.api(self.validator).get('/api/rcsa/controls/').json(), [])

    def test_link_risks_m2n_and_unmitigated_flag(self):
        r2 = self.new_risk('R2', 3, 3, 3)
        shared = self.new_control('CTRL-001', 'detective', self.owner1)
        res = self.api(self.validator).put(f'/api/rcsa/controls/{shared.id}/risks/', {'risk_ids': [self.risk.id, r2.id]}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(sorted(res.json()['risk_ids']), sorted([self.risk.id, r2.id]))
        rows = {r['id']: r for r in self.api(self.validator).get('/api/rcsa/risks/').json()}
        self.assertFalse(rows[self.risk.id]['no_controls'])
        c2 = self.new_control('CTRL-002', 'preventive', self.owner1, risks=[self.risk])
        self.assertEqual(c2.risks.count(), 1)
        # bir nəzarətin əlaqəsini götür
        self.api(self.validator).put(f'/api/rcsa/controls/{shared.id}/risks/', {'risk_ids': [self.risk.id]}, format='json')
        rows = {r['id']: r for r in self.api(self.validator).get('/api/rcsa/risks/').json()}
        self.assertTrue(rows[r2.id]['no_controls'])
        self.assertEqual(rows[self.risk.id]['control_count'], 2)

    def test_owner_list_for_catalog_admins_only_and_org_scoped(self):
        res = self.api(self.validator).get('/api/rcsa/owners/')
        self.assertEqual(res.status_code, 200)
        names = {u['username'] for u in res.json()}
        self.assertIn('owner1', names)
        self.assertNotIn('fvalidator', names)
        self.assertEqual(self.api(self.owner1).get('/api/rcsa/owners/').status_code, 403)
        self.assertEqual(self.api(self.org_admin).get('/api/rcsa/owners/').status_code, 403)

    def test_link_rejects_foreign_risk(self):
        foreign = self.new_risk('FR', 2, 2, 2, org=self.other_org)
        c = self.new_control('CTRL-001', 'detective', self.owner1)
        res = self.api(self.validator).put(f'/api/rcsa/controls/{c.id}/risks/', {'risk_ids': [foreign.id]}, format='json')
        self.assertEqual(res.status_code, 400)


class CampaignTests(RcsaBase):
    def test_only_validator_starts_campaign(self):
        for u in (self.plain, self.owner1, self.org_admin, self.superuser):
            res = self.api(u).post('/api/rcsa/campaigns/', {'name': 'X'}, format='json')
            self.assertEqual(res.status_code, 403, u.username)

    def test_snapshot_initial_state(self):
        c1 = self.new_control('CTRL-001', 'preventive', self.owner1, risks=[self.risk])
        camp = self.start_campaign()
        a = ControlAssessment.objects.get(campaign=camp, control=c1)
        self.assertEqual((a.design, a.operating, a.status), ('not_assessed', 'not_tested', 'pending'))
        self.assertEqual(a.owner_id, self.owner1.id)
        snap = RiskSnapshot.objects.get(campaign=camp, risk=self.risk)
        self.assertEqual((snap.natural_score, snap.natural_level), (80, 'critical'))
        self.assertEqual(snap.residual_score, 80, 'başlanğıcda qalıq risk = təbii risk')
        self.assertFalse(snap.no_controls)
        self.assertTrue(Notification.objects.filter(recipient=self.owner1, title__startswith='RCSA kampaniyası başladı').exists())

    def test_unmitigated_risk_flag_and_metrics(self):
        camp = self.start_campaign()
        snap = RiskSnapshot.objects.get(campaign=camp)
        self.assertTrue(snap.no_controls)
        res = self.api(self.validator).get(f'/api/rcsa/campaigns/{camp.id}/').json()
        self.assertEqual(res['metrics']['unmitigated_risks'], 1)

    def test_validation_errors(self):
        self.start_campaign('A')
        api = self.api(self.validator)
        self.assertEqual(api.post('/api/rcsa/campaigns/', {'name': 'a'}, format='json').status_code, 400)   # dublikat
        self.assertEqual(api.post('/api/rcsa/campaigns/', {'name': ''}, format='json').status_code, 400)
        self.assertEqual(api.post('/api/rcsa/campaigns/', {'name': 'B', 'campaign_type': 'adhoc'}, format='json').status_code, 400)
        self.assertEqual(api.post('/api/rcsa/campaigns/', {'name': 'C', 'campaign_type': 'adhoc', 'adhoc_reason': 'Kritik insident'}, format='json').status_code, 201)
        self.assertEqual(api.post('/api/rcsa/campaigns/', {'name': 'D', 'start_date': '2026-05-02', 'end_date': '2026-05-01'}, format='json').status_code, 400)

    def test_uat01_new_risk_creates_card_and_notifies(self):
        camp = self.start_campaign()
        risk = self.new_risk('Yeni risk', 4, 3, 3, creator=self.owner1)
        snap = RiskSnapshot.objects.get(campaign=camp, risk=risk)
        self.assertEqual((snap.residual_score, snap.natural_score), (36, 36))
        self.assertTrue(snap.no_controls)
        self.assertTrue(Notification.objects.filter(recipient=self.owner1, title__contains='Yeni risk').exists())
        self.assertTrue(Notification.objects.filter(recipient=self.validator, title__contains='Yeni risk').exists())

    def test_new_risk_ignores_closed_campaign_and_other_orgs(self):
        camp = self.start_campaign()
        self.api(self.validator).post(f'/api/rcsa/campaigns/{camp.id}/close/')
        risk = self.new_risk('Sonra', 2, 2, 2)
        self.assertFalse(RiskSnapshot.objects.filter(campaign=camp, risk=risk).exists())
        camp2 = self.start_campaign('2026-Q5')
        other = self.new_risk('Yad', 2, 2, 2, org=self.other_org)
        self.assertFalse(RiskSnapshot.objects.filter(campaign=camp2, risk=other).exists())

    def test_link_added_during_open_campaign_creates_assessment(self):
        camp = self.start_campaign()
        c = self.new_control('CTRL-001', 'preventive', self.owner1)
        self.api(self.validator).put(f'/api/rcsa/controls/{c.id}/risks/', {'risk_ids': [self.risk.id]}, format='json')
        self.assertTrue(ControlAssessment.objects.filter(campaign=camp, control=c).exists())
        self.assertFalse(RiskSnapshot.objects.get(campaign=camp, risk=self.risk).no_controls)


class AssessmentTests(RcsaBase):
    def setUp(self):
        self.control = self.new_control('CTRL-001', 'preventive', self.owner1, risks=[self.risk])
        self.camp = self.start_campaign()
        self.a = ControlAssessment.objects.get(campaign=self.camp, control=self.control)

    def snap(self):
        return RiskSnapshot.objects.get(campaign=self.camp, risk=self.risk)

    def test_uat02_effective_requires_evidence_test_date_and_methodology(self):
        owner = self.owner1
        r = self.fill(owner, self.a)
        self.assertEqual(r.status_code, 400)
        self.assertIn('sübut', ' '.join(r.json()['operating']).lower())
        self.assertEqual(self.upload(owner, self.a).status_code, 201)
        r = self.api(owner).patch(f'/api/rcsa/assessments/{self.a.id}/', {'design': 'adequate', 'operating': 'effective', 'methodology_confirmed': True}, format='json')
        self.assertEqual(r.status_code, 400)       # test tarixi yoxdur
        self.assertEqual(self.fill(owner, self.a, confirmed=False).status_code, 400)   # metodologiya təsdiqlənməyib
        self.assertEqual(self.fill(owner, self.a).status_code, 200)
        # «Qismən effektiv» üçün də eyni qayda
        a2_control = self.new_control('CTRL-002', 'detective', self.owner1)
        self.api(self.validator).put(f'/api/rcsa/controls/{a2_control.id}/risks/', {'risk_ids': [self.risk.id]}, format='json')
        a2 = ControlAssessment.objects.get(campaign=self.camp, control=a2_control)
        self.assertEqual(self.fill(owner, a2, operating='partially_effective').status_code, 400)
        # «Effektiv deyil» sübut tələb etmir
        self.assertEqual(self.fill(owner, a2, design='inadequate', operating='ineffective').status_code, 200)

    def test_test_method_is_required_for_effective_and_must_be_valid(self):
        self.upload(self.owner1, self.a)
        r = self.fill(self.owner1, self.a, method='none')
        self.assertEqual(r.status_code, 400)
        self.assertIn('metodu', ' '.join(r.json()['operating']).lower())
        self.assertEqual(self.fill(self.owner1, self.a, method='guess').status_code, 400)
        for m in ('inspection', 'inquiry', 'observation', 'reperformance'):
            self.assertEqual(self.fill(self.owner1, self.a, method=m).status_code, 200, m)

    def test_operating_not_tested_with_design_assessed_is_not_tested_not_unassessed(self):
        self.api(self.owner1).patch(f'/api/rcsa/assessments/{self.a.id}/', {'design': 'adequate'}, format='json')
        data = self.api(self.owner1).get(f'/api/rcsa/assessments/{self.a.id}/').json()
        self.assertEqual(data['effectiveness'], 'not_tested')

    def test_partially_adequate_design_gives_partial_credit(self):
        self.complete(self.owner1, self.a, design='partially_adequate')
        self.validate(self.validator, self.a)
        snap = self.snap()
        self.assertEqual((snap.residual_probability, snap.residual_score), (3, 60))      # kredit 1: 4 -> 3

    def test_mixed_preventive_and_detective_reduce_both_dimensions(self):
        det = self.new_control('CTRL-004', 'detective', self.owner2, risks=[self.risk])
        camp = self.start_campaign('mixed')
        a_prev = ControlAssessment.objects.get(campaign=camp, control=self.control)
        a_det = ControlAssessment.objects.get(campaign=camp, control=det)
        self.complete(self.owner1, a_prev)
        self.complete(self.owner2, a_det)
        self.validate(self.validator, a_prev)
        self.validate(self.validator, a_det)
        snap = RiskSnapshot.objects.get(campaign=camp, risk=self.risk)
        # Excel v25: qalıq ehtimal preventivdən (4->2), qalıq təsir detektivdən (4->2): 5 x 2 x 2
        self.assertEqual((snap.residual_probability, snap.residual_impact, snap.residual_score), (2, 2, 20))

    def test_combined_control_splits_credit(self):
        comb = self.new_control('CTRL-005', 'combined', self.owner2)
        r2 = self.new_risk('R2', 5, 4, 4)
        self.api(self.validator).put(f'/api/rcsa/controls/{comb.id}/risks/', {'risk_ids': [r2.id]}, format='json')
        camp = self.start_campaign('comb')
        a = ControlAssessment.objects.get(campaign=camp, control=comb)
        self.complete(self.owner2, a)
        self.validate(self.validator, a)
        snap = RiskSnapshot.objects.get(campaign=camp, risk=r2)
        self.assertEqual((snap.residual_probability, snap.residual_impact), (3, 3))   # kredit 2 -> 1 + 1

    def test_future_test_date_rejected(self):
        self.upload(self.owner1, self.a)
        r = self.fill(self.owner1, self.a, test_date=timezone.localdate() + datetime.timedelta(days=1))
        self.assertEqual(r.status_code, 400)

    def test_removing_evidence_then_submit_blocked(self):
        self.complete_draft_only()
        ev = self.a.evidences.get()
        self.api(self.owner1).delete(f'/api/rcsa/evidence/{ev.id}/')
        r = self.api(self.owner1).post(f'/api/rcsa/assessments/{self.a.id}/submit/')
        self.assertEqual(r.status_code, 400)

    def complete_draft_only(self):
        self.upload(self.owner1, self.a)
        self.fill(self.owner1, self.a)

    def test_submit_requires_assessed_values(self):
        r = self.api(self.owner1).post(f'/api/rcsa/assessments/{self.a.id}/submit/')
        self.assertEqual(r.status_code, 400)

    def test_only_owner_can_edit(self):
        self.upload(self.owner1, self.a)
        for u in (self.owner2, self.validator, self.superuser, self.org_admin):
            self.assertIn(self.fill(u, self.a).status_code, (403, 404), u.username)
        self.assertEqual(self.upload(self.owner2, self.a).status_code, 404)

    def test_uat03_sod_and_validation_flow(self):
        self.complete(self.owner1, self.a)
        self.a.refresh_from_db()
        self.assertEqual(self.a.status, 'submitted')
        # göndərilmiş qiymətləndirmə dəyişdirilə bilməz
        self.assertEqual(self.fill(self.owner1, self.a).status_code, 409)
        # qalıq risk təsdiqdən əvvəl 0 bal azalır
        self.assertEqual(self.snap().residual_score, 80)
        # owner, superuser, qurum admini, adi istifadəçi təsdiqləyə bilməz
        for u in (self.owner1, self.superuser, self.org_admin, self.plain, self.foreign_validator):
            self.assertIn(self.validate(u, self.a).status_code, (403, 404), u.username)
        self.assertEqual(self.snap().residual_score, 80)
        self.assertEqual(self.validate(self.validator, self.a).status_code, 200)
        self.a.refresh_from_db()
        self.assertEqual((self.a.status, self.a.validator_id), ('approved', self.validator.id))
        # preventiv + effektiv -> ehtimal 4 -> 2 : 5*2*4 = 40
        self.assertEqual((self.snap().residual_probability, self.snap().residual_impact, self.snap().residual_score), (2, 4, 40))

    def test_validator_who_owns_control_cannot_approve_own(self):
        control = self.new_control('CTRL-009', 'detective', self.validator, risks=[self.risk])
        camp = self.start_campaign('own')
        a = ControlAssessment.objects.get(campaign=camp, control=control)
        self.complete(self.validator, a)
        self.assertEqual(self.validate(self.validator, a).status_code, 403)
        self.assertEqual(self.validate(self.validator2, a).status_code, 200)

    def test_challenge_returns_to_first_line_with_mandatory_comment(self):
        self.complete(self.owner1, self.a)
        self.assertEqual(self.validate(self.validator, self.a, 'challenge').status_code, 400)
        self.assertEqual(self.validate(self.validator, self.a, 'challenge', 'Sübut oxunmur').status_code, 200)
        self.a.refresh_from_db()
        self.assertEqual(self.a.status, 'challenged')
        self.assertEqual(self.snap().residual_score, 80)
        self.assertTrue(Notification.objects.filter(recipient=self.owner1, title__startswith='Etiraz edildi').exists())
        # 1-ci xətt yenidən redaktə edib göndərə bilir
        self.assertEqual(self.upload(self.owner1, self.a, name='yeni.pdf').status_code, 201)
        self.assertEqual(self.api(self.owner1).post(f'/api/rcsa/assessments/{self.a.id}/submit/').status_code, 200)
        self.assertEqual(self.validate(self.validator, self.a).status_code, 200)

    def test_reassess_decision(self):
        self.complete(self.owner1, self.a)
        self.assertEqual(self.validate(self.validator, self.a, 'reassess').status_code, 400)
        self.assertEqual(self.validate(self.validator, self.a, 'reassess', 'Metodologiya uyğun deyil').status_code, 200)
        self.a.refresh_from_db()
        self.assertEqual(self.a.status, 'reassess')
        self.assertEqual(self.validate(self.validator, self.a, 'bilinmir').status_code, 409)   # artıq validasiya gözləmir

    def test_cannot_validate_unsubmitted_or_invalid_decision(self):
        self.assertEqual(self.validate(self.validator, self.a).status_code, 409)
        self.complete(self.owner1, self.a)
        self.assertEqual(self.validate(self.validator, self.a, 'maybe').status_code, 400)

    def test_uat04_multiple_controls_worst_case(self):
        pam = self.new_control('CTRL-002', 'preventive', self.owner2, risks=[self.risk])
        polp = self.new_control('CTRL-003', 'preventive', self.owner1, risks=[self.risk])
        camp = self.start_campaign('multi')
        a_mfa = ControlAssessment.objects.get(campaign=camp, control=self.control)
        a_pam = ControlAssessment.objects.get(campaign=camp, control=pam)
        a_polp = ControlAssessment.objects.get(campaign=camp, control=polp)
        self.complete(self.owner1, a_mfa)                                               # MFA = Effektiv
        self.assertEqual(self.fill(self.owner2, a_pam, design='inadequate', operating='ineffective').status_code, 200)
        self.assertEqual(self.api(self.owner2).post(f'/api/rcsa/assessments/{a_pam.id}/submit/').status_code, 200)   # PAM = Effektiv deyil
        self.complete(self.owner1, a_polp, operating='partially_effective')             # PoLP = Qismən
        for a in (a_mfa, a_pam, a_polp):
            self.assertEqual(self.validate(self.validator, a).status_code, 200)
        snap = RiskSnapshot.objects.get(campaign=camp, risk=self.risk)
        # ən zəif həlqə: PAM (kredit 0) -> qalıq risk = təbii risk
        self.assertEqual(snap.residual_score, 80)
        self.assertEqual(snap.assessments.count(), 3)

    def test_uat05_double_dipping_in_integration(self):
        det = self.new_control('CTRL-004', 'detective', self.owner1)
        r2 = self.new_risk('R2', 5, 4, 4)
        self.api(self.validator).put(f'/api/rcsa/controls/{det.id}/risks/', {'risk_ids': [r2.id]}, format='json')
        camp = self.start_campaign('dd')
        a = ControlAssessment.objects.get(campaign=camp, control=det)
        self.complete(self.owner1, a)
        self.validate(self.validator, a)
        snap = RiskSnapshot.objects.get(campaign=camp, risk=r2)
        self.assertEqual((snap.residual_probability, snap.residual_impact), (4, 2))    # detektiv yalnız təsiri azaldır

    def test_expert_residual_requires_justification_and_validator(self):
        snap = self.snap()
        url = f'/api/rcsa/snapshots/{snap.id}/expert/'
        self.assertEqual(self.api(self.validator).post(url, {'probability': 2, 'impact': 3}, format='json').status_code, 400)
        self.assertEqual(self.api(self.validator).post(url, {'probability': 0, 'impact': 3, 'justification': 'x'}, format='json').status_code, 400)
        self.assertEqual(self.api(self.validator).post(url, {'probability': 2.5, 'impact': 3, 'justification': 'x'}, format='json').status_code, 400)
        self.assertEqual(self.api(self.owner1).post(url, {'probability': 2, 'impact': 3, 'justification': 'x'}, format='json').status_code, 403)
        self.assertEqual(self.api(self.superuser).post(url, {'probability': 2, 'impact': 3, 'justification': 'x'}, format='json').status_code, 403)
        res = self.api(self.validator).post(url, {'probability': 2, 'impact': 3, 'justification': 'Kompensasiya edici nəzarətlər var'}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual((res.json()['residual_score'], res.json()['residual_mode']), (30, 'expert'))
        res = self.api(self.validator).delete(url)
        self.assertEqual((res.json()['residual_score'], res.json()['residual_mode']), (80, 'computed'))

    def test_uat08_closed_campaign_is_immutable_for_everyone(self):
        self.complete(self.owner1, self.a)
        self.validate(self.validator, self.a)
        before = self.snap().residual_score
        self.assertEqual(self.api(self.owner1).post(f'/api/rcsa/campaigns/{self.camp.id}/close/').status_code, 403)
        self.assertEqual(self.api(self.superuser).post(f'/api/rcsa/campaigns/{self.camp.id}/close/').status_code, 403)
        self.assertEqual(self.api(self.validator).post(f'/api/rcsa/campaigns/{self.camp.id}/close/').status_code, 200)
        self.assertEqual(self.api(self.validator).post(f'/api/rcsa/campaigns/{self.camp.id}/close/').status_code, 409)
        # heç kim (admin daxil) köhnə qiymətləndirmə və sübutları dəyişə bilməz
        self.assertEqual(self.fill(self.owner1, self.a).status_code, 409)
        self.assertEqual(self.upload(self.owner1, self.a).status_code, 409)
        self.assertEqual(self.api(self.owner1).delete(f'/api/rcsa/evidence/{self.a.evidences.first().id}/').status_code, 409)
        self.assertEqual(self.validate(self.validator, self.a).status_code, 409)
        snap = self.snap()
        self.assertEqual(self.api(self.validator).post(f'/api/rcsa/snapshots/{snap.id}/expert/', {'probability': 1, 'impact': 1, 'justification': 'x'}, format='json').status_code, 409)
        # reyestr və kataloq sonradan dəyişsə də arxiv toxunulmaz qalır
        self.risk.probability = 1
        self.risk.save()
        from . import services
        services.sync_risk_snapshot(self.risk)
        self.control.title = 'Dəyişdirildi'
        self.control.save()
        self.api(self.validator).put(f'/api/rcsa/controls/{self.control.id}/risks/', {'risk_ids': []}, format='json')
        snap.refresh_from_db()
        self.a.refresh_from_db()
        self.assertEqual((snap.probability, snap.residual_score), (4, before))
        self.assertEqual(self.a.control_title, 'Nəzarət CTRL-001')
        self.assertEqual(snap.assessments.count(), 1)

    def test_open_campaign_follows_risk_register_changes(self):
        self.risk.probability = 2
        self.risk.save()
        from . import services
        services.sync_risk_snapshot(self.risk)
        self.assertEqual(self.snap().natural_score, 40)

    def test_visibility_rules(self):
        c2 = self.new_control('CTRL-002', 'detective', self.owner2, risks=[self.risk])
        camp = self.start_campaign('vis')
        a2 = ControlAssessment.objects.get(campaign=camp, control=c2)
        mine = self.api(self.owner1).get(f'/api/rcsa/campaigns/{camp.id}/assessments/').json()
        self.assertEqual({x['control_code'] for x in mine}, {'CTRL-001'})
        self.assertEqual(self.api(self.owner1).get(f'/api/rcsa/assessments/{a2.id}/').status_code, 404)
        allv = self.api(self.validator).get(f'/api/rcsa/campaigns/{camp.id}/assessments/').json()
        self.assertEqual({x['control_code'] for x in allv}, {'CTRL-001', 'CTRL-002'})
        self.assertEqual(len(self.api(self.org_admin).get(f'/api/rcsa/campaigns/{camp.id}/assessments/').json()), 2)
        self.assertEqual(self.api(self.owner1).get(f'/api/rcsa/campaigns/{camp.id}/risks/').status_code, 403)
        self.assertEqual(len(self.api(self.validator).get(f'/api/rcsa/campaigns/{camp.id}/risks/').json()), 1)
        # başqa qurumun validatoru görmür
        self.assertEqual(self.api(self.foreign_validator).get(f'/api/rcsa/assessments/{a2.id}/').status_code, 404)

    def test_campaign_metrics_three_levels(self):
        self.complete(self.owner1, self.a)
        m = self.api(self.validator).get(f'/api/rcsa/campaigns/{self.camp.id}/').json()['metrics']
        self.assertEqual((m['assessed_pct'], m['tested_pct'], m['validated_pct']), (100, 100, 0))
        self.validate(self.validator, self.a)
        m = self.api(self.validator).get(f'/api/rcsa/campaigns/{self.camp.id}/').json()['metrics']
        self.assertEqual(m['validated_pct'], 100)


class EvidenceTests(RcsaBase):
    def setUp(self):
        self.control = self.new_control('CTRL-001', 'preventive', self.owner1, risks=[self.risk])
        self.camp = self.start_campaign()
        self.a = ControlAssessment.objects.get(campaign=self.camp, control=self.control)

    def test_whitelist_size_and_magic_bytes(self):
        bad_ext = self.upload(self.owner1, self.a, 'virus.exe', b'MZ\x90\x00')
        self.assertEqual(bad_ext.status_code, 400)
        self.assertEqual(self.upload(self.owner1, self.a, 'fake.pdf', b'MZ\x90\x00not a pdf').status_code, 400)
        self.assertEqual(self.upload(self.owner1, self.a, 'fake.png', PDF).status_code, 400)
        self.assertEqual(self.upload(self.owner1, self.a, 'fake.docx', b'PK\x03\x04junk').status_code, 400)
        self.assertEqual(self.upload(self.owner1, self.a, 'x.txt', b'abc\x00def').status_code, 400)
        self.assertEqual(self.upload(self.owner1, self.a, 'boş.pdf', b'').status_code, 400)
        self.assertEqual(self.upload(self.owner1, self.a, 'script.sh', b'#!/bin/sh').status_code, 400)
        self.assertEqual(self.a.evidences.count(), 0)

    def test_size_limit(self):
        from . import services
        old = services.EVIDENCE_MAX_BYTES
        services.EVIDENCE_MAX_BYTES = 10
        try:
            self.assertEqual(self.upload(self.owner1, self.a, 'a.pdf', PDF).status_code, 400)
        finally:
            services.EVIDENCE_MAX_BYTES = old

    def test_valid_files_hash_and_safe_storage_name(self):
        import hashlib, io, zipfile
        res = self.upload(self.owner1, self.a, '../../etc/passwd.pdf')
        self.assertEqual(res.status_code, 201, res.content)
        ev = self.a.evidences.get()
        self.assertEqual(ev.sha256, hashlib.sha256(PDF).hexdigest())
        self.assertEqual(ev.original_name, 'passwd.pdf')
        self.assertTrue(ev.file.name.startswith('rcsa/') and '..' not in ev.file.name)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as zf:
            zf.writestr('[Content_Types].xml', '<x/>')
            zf.writestr('xl/workbook.xml', '<x/>')
        self.assertEqual(self.upload(self.owner1, self.a, 'cədvəl.xlsx', buf.getvalue()).status_code, 201)
        self.assertEqual(self.upload(self.owner1, self.a, 'log.log', 'xəta 12:00 uğursuz giriş\n'.encode()).status_code, 201)

    def test_download_permissions_and_headers(self):
        self.upload(self.owner1, self.a)
        ev = self.a.evidences.get()
        url = f'/api/rcsa/evidence/{ev.id}/download/'
        res = self.api(self.owner1).get(url)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(b''.join(res.streaming_content), PDF)
        self.assertEqual(res['X-Content-Type-Options'], 'nosniff')
        self.assertIn('attachment', res['Content-Disposition'])
        self.assertEqual(self.api(self.validator).get(url).status_code, 200)
        self.assertEqual(self.api(self.owner2).get(url).status_code, 404)
        self.assertEqual(self.api(self.foreign_validator).get(url).status_code, 404)

    def test_av_hook_can_reject(self):
        from rest_framework.exceptions import ValidationError
        import rcsa.test_flow as me

        def reject(f):
            raise ValidationError({'file': ['Zərərli fayl']})
        me.reject_hook = reject
        with override_settings(RCSA_AV_SCAN_HOOK='rcsa.test_flow.reject_hook'):
            self.assertEqual(self.upload(self.owner1, self.a).status_code, 400)
        self.assertEqual(self.a.evidences.count(), 0)


class SettingsTests(RcsaBase):
    def test_configurable_thresholds_and_credits(self):
        from .models import RcsaSettings
        RcsaSettings.objects.update_or_create(organization=self.org, defaults={'critical_min': 90, 'high_min': 50})
        control = self.new_control('CTRL-001', 'preventive', self.owner1, risks=[self.risk])
        camp = self.start_campaign()
        snap = RiskSnapshot.objects.get(campaign=camp, risk=self.risk)
        self.assertEqual((snap.natural_score, snap.natural_level), (80, 'high'))
        me = self.api(self.validator).get('/api/rcsa/me/').json()
        self.assertEqual(me['thresholds']['critical_min'], 90)

    def test_me_endpoint_roles(self):
        self.new_control('CTRL-001', 'preventive', self.owner1)
        v = self.api(self.validator).get('/api/rcsa/me/').json()
        o = self.api(self.owner1).get('/api/rcsa/me/').json()
        s = self.api(self.superuser).get('/api/rcsa/me/').json()
        self.assertEqual((v['is_validator'], v['can_manage_catalog']), (True, True))
        self.assertEqual((o['is_validator'], o['can_manage_catalog'], o['owns_controls']), (False, False, True))
        self.assertEqual((s['is_validator'], s['can_manage_catalog'], s['can_view_all']), (False, True, True))

    def test_requires_authentication(self):
        self.assertIn(APIClient().get('/api/rcsa/me/').status_code, (401, 403))
