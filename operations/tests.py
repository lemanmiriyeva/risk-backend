from django.core.management import call_command
from rest_framework.test import APIClient, APITestCase

from authentication.models import Organization, User
from core.models import Module

from .models import Operation, OperationApprovalStep


def make_user(username, org, **extra):
    return User.objects.create_user(
        username=username, email=f'{username}@example.az', password='x',
        firstname=username.title(), lastname='Test', organization=org,
        two_fa_confirmed=True, is_approved=True, **extra,
    )


class OperationVisibilityTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('seed_modules')
        cls.org = Organization.objects.create(title='A')
        cls.alice = make_user('alice', cls.org)
        cls.bob = make_user('bob', cls.org)
        cls.org_admin = make_user('orgadmin', cls.org, is_org_admin=True)
        cls.root = make_user('root', None, is_superuser=True)
        cls.op_a = Operation.objects.create(user=cls.alice, organization=cls.org, category_code='x',
                                            category_title='A-nın', description='a')
        cls.op_b = Operation.objects.create(user=cls.bob, organization=cls.org, category_code='x',
                                            category_title='B-nin', description='b',
                                            operation_type=Operation.TYPE_APPROVAL,
                                            status=Operation.STATUS_PENDING, current_step=1, total_steps=1)
        OperationApprovalStep.objects.create(operation=cls.op_b, step_number=1, approver=cls.alice)

    def get(self, user, url):
        c = APIClient()
        c.force_authenticate(user)
        return c.get(url)

    def ids(self, user, url='/api/operations/'):
        data = self.get(user, url).json()
        rows = data['results'] if isinstance(data, dict) and 'results' in data else data
        return {r['id'] for r in rows}

    def test_everyone_sees_only_own_operations(self):
        self.assertEqual(self.ids(self.alice), {self.op_a.id})
        self.assertEqual(self.ids(self.bob), {self.op_b.id})
        self.assertEqual(self.ids(self.org_admin), set())   # qurum admini də yalnız özününkünü görür
        self.assertEqual(self.ids(self.root), set())

    def test_incoming_shows_what_waits_for_my_approval(self):
        self.assertEqual(self.ids(self.alice, '/api/operations/?scope=incoming'), {self.op_b.id})
        self.assertEqual(self.ids(self.bob, '/api/operations/?scope=incoming'), set())

    def test_operations_module_is_public(self):
        self.assertTrue(Module.objects.get(code='operations').is_public)


class ActivityLogAccessTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('seed_modules')
        cls.org = Organization.objects.create(title='A')
        cls.org_admin = make_user('orgadmin', cls.org, is_org_admin=True)
        cls.root = make_user('root', None, is_superuser=True)
        Module.objects.get_or_create(code='activity_logs', defaults={'title': 'Tarixçə', 'url_endpoint': 'loqlar'})

    def test_only_superuser(self):
        c = APIClient()
        c.force_authenticate(self.org_admin)
        self.assertEqual(c.get('/api/activity-logs/').status_code, 403)
        urls = [m['url_endpoint'] for m in c.get('/api/modules/').json()]
        self.assertNotIn('loqlar', urls)
        c.force_authenticate(self.root)
        self.assertEqual(c.get('/api/activity-logs/').status_code, 200)
