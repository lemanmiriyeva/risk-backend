from django.core.management import call_command
from django.test import override_settings
from rest_framework.test import APIClient, APITestCase

from authentication.models import Organization, User
from core.models import Module
from inventory.models import Inventory

from .models import Risk, RiskLog


def make_user(username, org):
    return User.objects.create_user(
        username=username, email=f'{username}@example.az', password='x', firstname=username.title(), lastname='Test',
        organization=org, two_fa_confirmed=True, is_approved=True,
    )


class RiskFieldsTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('seed_modules')
        Module.objects.filter(code='risk').update(is_public=True)
        cls.org = Organization.objects.create(title='A')
        cls.user = make_user('u', cls.org)
        cls.inv = Inventory.objects.create(product_name='Server', owner_type='aparat')
        cls.risk = Risk.objects.create(
            designation='R1', asset_value=3, probability=3, impact=3, treatment_option='mitigation', inventory=cls.inv,
            organization=cls.org, international_framework='ISO 27001 A.5.15', created_by=cls.user,
        )

    def api(self):
        c = APIClient()
        c.force_authenticate(self.user)
        return c

    def payload(self, **extra):
        return {'designation': 'Yeni', 'asset_value': 2, 'probability': 2, 'impact': 2, 'treatment_option': 'prevention',
                'inventory_id': self.inv.id, **extra}

    def test_national_legal_reference_is_removed_everywhere(self):
        self.assertNotIn('national_legal_reference', [f.name for f in Risk._meta.get_fields()])
        data = self.api().get(f'/api/risk/{self.risk.id}/').json()
        self.assertNotIn('national_legal_reference', data)
        with override_settings(RISK_SHOW_INTERNATIONAL_FRAMEWORK=True):
            self.assertNotIn('national_legal_reference', self.api().get(f'/api/risk/{self.risk.id}/').json())
        # göndərilsə də sakitcə yox sayılır (model sahəsi yoxdur)
        res = self.api().post('/api/risk/', self.payload(national_legal_reference='Qanun №1'), format='json')
        self.assertEqual(res.status_code, 201, res.content)
        self.assertFalse(hasattr(Risk.objects.get(pk=res.json()['id']), 'national_legal_reference'))

    def test_international_framework_hidden_by_default(self):
        data = self.api().get(f'/api/risk/{self.risk.id}/').json()
        self.assertNotIn('international_framework', data)
        self.assertNotIn('international_framework', self.api().get('/api/risk/').json()['results'][0])
        # gizli sahəyə yazmaq da mümkün deyil, mövcud dəyər isə qorunur
        res = self.api().patch(f'/api/risk/{self.risk.id}/', {'international_framework': 'dəyişdi', 'probability': 4}, format='json')
        self.assertEqual(res.status_code, 200)
        self.risk.refresh_from_db()
        self.assertEqual(self.risk.international_framework, 'ISO 27001 A.5.15')
        self.assertEqual(self.risk.probability, 4)

    @override_settings(RISK_SHOW_INTERNATIONAL_FRAMEWORK=True)
    def test_international_framework_can_be_enabled_later(self):
        data = self.api().get(f'/api/risk/{self.risk.id}/').json()
        self.assertEqual(data['international_framework'], 'ISO 27001 A.5.15')
        res = self.api().patch(f'/api/risk/{self.risk.id}/', {'international_framework': 'CIS v8'}, format='json')
        self.assertEqual(res.json()['international_framework'], 'CIS v8')
        found = self.api().get('/api/risk/?search=CIS').json()['results']
        self.assertEqual([r['id'] for r in found], [self.risk.id])

    def test_search_ignores_hidden_field(self):
        self.assertEqual(self.api().get('/api/risk/?search=ISO').json()['results'], [])
        self.assertEqual(len(self.api().get('/api/risk/?search=R1').json()['results']), 1)

    def test_config_endpoint(self):
        self.assertEqual(self.api().get('/api/risk/config/').json(), {'show_international_framework': False})
        with override_settings(RISK_SHOW_INTERNATIONAL_FRAMEWORK=True):
            self.assertEqual(self.api().get('/api/risk/config/').json(), {'show_international_framework': True})
        self.assertIn(APIClient().get('/api/risk/config/').status_code, (401, 403))

    def test_delete_snapshot_keeps_hidden_value_for_audit(self):
        self.assertEqual(self.api().delete(f'/api/risk/{self.risk.id}/').status_code, 204)
        log = RiskLog.objects.filter(action_type='deleted').latest('timestamp')
        self.assertEqual(log.risk_snapshot['international_framework'], 'ISO 27001 A.5.15')
        self.assertNotIn('national_legal_reference', log.risk_snapshot)

    def test_change_log_tracks_framework_not_national(self):
        from . import services
        self.assertIn('international_framework', services.TRACKED_FIELDS)
        self.assertNotIn('national_legal_reference', services.TRACKED_FIELDS)
