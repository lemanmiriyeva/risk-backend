import datetime

from django.core.management import call_command
from rest_framework.test import APIClient, APITestCase

from authentication.models import Department, Organization, Role, User
from core.models import Module


def make_user(username, org, **extra):
    return User.objects.create_user(
        username=username, email=f'{username}@example.az', password='x',
        firstname=username.title(), lastname='Test', organization=org,
        two_fa_confirmed=True, is_approved=True, **extra,
    )


class StructureApiTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('seed_modules')
        cls.org = Organization.objects.create(title='A')
        cls.other = Organization.objects.create(title='B')
        cls.dep = Department.objects.create(title='IT', organization=cls.org)
        cls.child = Department.objects.create(title='Dəstək', organization=cls.org, parent=cls.dep)
        cls.foreign_dep = Department.objects.create(title='Xarici', organization=cls.other)
        cls.boss = Role.objects.create(title='Rəis', department=cls.dep, order=1)
        cls.staff = Role.objects.create(title='Mütəxəssis', department=cls.dep, order=5)
        cls.u1 = make_user('staff', cls.org, department=cls.dep, role=cls.staff, work_phone_number='1234',
                           birth_date=datetime.date(1990, 5, 17), phone_number='+994501112233')
        cls.u2 = make_user('boss', cls.org, department=cls.dep, role=cls.boss)
        cls.u3 = make_user('norole', cls.org, department=cls.dep)
        cls.hidden = make_user('foreign', cls.other, department=cls.foreign_dep)
        cls.inactive = make_user('gone', cls.org, department=cls.dep)
        User.objects.filter(pk=cls.inactive.pk).update(is_active=False)

    def get(self, user, url='/api/structure/'):
        c = APIClient()
        c.force_authenticate(user)
        return c.get(url)

    def test_requires_login(self):
        self.assertEqual(APIClient().get('/api/structure/').status_code, 401)

    def test_users_sorted_by_role_order_and_scoped_to_org(self):
        data = self.get(self.u1).json()
        names = [u['firstname'] for u in data['users']]
        self.assertEqual(names[:2], ['Boss', 'Staff'])          # rəis əvvəl, vəzifəsizlər sonda
        self.assertEqual(names[-1], 'Norole')
        self.assertNotIn('Foreign', names)
        self.assertNotIn('Gone', names)
        self.assertEqual({d['title'] for d in data['departments']}, {'IT', 'Dəstək'})
        self.assertEqual(data['me'], {'user_id': self.u1.id, 'department_id': self.dep.id})
        self.assertEqual(data['organizations'], [])

    def test_no_sensitive_fields(self):
        row = next(u for u in self.get(self.u1).json()['users'] if u['id'] == self.u1.id)
        self.assertEqual(row['work_phone'], '1234')
        self.assertEqual(row['email'], 'staff@example.az')
        self.assertEqual(row['birth_date'], '1990-05-17')
        self.assertNotIn('phone_number', row)
        self.assertNotIn('fin_kod', row)

    def test_superuser_can_pick_organization(self):
        su = make_user('root', None, is_superuser=True)
        data = self.get(su, f'/api/structure/?organization={self.other.id}').json()
        self.assertEqual(data['organization']['id'], self.other.id)
        self.assertEqual([u['firstname'] for u in data['users']], ['Foreign'])
        self.assertEqual(len(data['organizations']), 2)

    def test_module_is_public_and_bound_to_orgs(self):
        m = Module.objects.get(code='structure')
        self.assertTrue(m.is_public)
        self.assertEqual(set(m.permitted_organizations.values_list('id', flat=True)), {self.org.id, self.other.id} | set(
            Organization.objects.values_list('id', flat=True)))
        urls = [x['url_endpoint'] for x in self.get(self.u1, '/api/modules/').json()]
        self.assertIn('struktur', urls)
