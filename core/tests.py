from django.test import TestCase

from core.models import Module, SubModule

# Create your tests here.


class HiddenModuleTests(TestCase):
    """Modul gizlədilərsə (test rejimi) yalnız superuser görür; icazəsi olmayan isə heç vaxt görmür."""

    def setUp(self):
        from rest_framework.test import APIClient
        from authentication.models import User
        self.APIClient = APIClient
        self.root = User.objects.create_user(username='root', email='root@t.az', password='x', is_superuser=True, is_staff=True)
        self.allowed = User.objects.create_user(username='allowed', email='allowed@t.az', password='x')
        self.other = User.objects.create_user(username='other', email='other@t.az', password='x')
        self.mod = Module.objects.create(title='Test modul', code='test-mod', url_endpoint='test-mod')
        self.sub = SubModule.objects.create(module=self.mod, title='Alt', code='test-sub', url_endpoint='alt')
        self.mod.permitted_users.add(self.allowed)
        self.sub.permitted_users.add(self.allowed)

    def _titles(self, user):
        c = self.APIClient(); c.force_authenticate(user)
        return [m['title'] for m in c.get('/api/modules/').json()]

    def test_no_permission_means_not_listed(self):
        self.assertIn('Test modul', self._titles(self.allowed))
        self.assertNotIn('Test modul', self._titles(self.other))

    def test_hidden_module_visible_only_to_superuser(self):
        self.mod.is_hidden = True; self.mod.save()
        self.assertNotIn('Test modul', self._titles(self.allowed))
        self.assertFalse(self.mod.has_permission(self.allowed))
        self.assertFalse(self.sub.has_permission(self.allowed))
        self.assertIn('Test modul', self._titles(self.root))
        self.assertTrue(self.mod.has_permission(self.root))

    def test_hidden_public_module_not_listed(self):
        self.mod.is_public = True; self.mod.is_hidden = True; self.mod.save()
        self.assertNotIn('Test modul', self._titles(self.other))
        self.assertFalse(self.sub.has_permission(self.other))

    def test_superuser_can_toggle_hidden(self):
        c = self.APIClient(); c.force_authenticate(self.root)
        r = c.post('/api/modules/organization-access/', {'target': 'module_hidden', 'id': self.mod.id, 'grant': True}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.mod.refresh_from_db(); self.assertTrue(self.mod.is_hidden)
        c.force_authenticate(self.allowed)
        r = c.post('/api/modules/organization-access/', {'target': 'module_hidden', 'id': self.mod.id, 'grant': False}, format='json')
        self.assertEqual(r.status_code, 403)
