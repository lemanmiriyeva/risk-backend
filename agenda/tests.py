import datetime

from django.core.management import call_command
from django.utils import timezone
from rest_framework.test import APIClient, APITestCase

from authentication.models import Organization, User
from bulletin.models import NewsPost
from core.models import Module

from .models import CalendarEntry


def make_user(username, org=None, **extra):
    return User.objects.create_user(
        username=username, email=f'{username}@example.az', password='x',
        firstname=username.title(), lastname='Test', organization=org,
        two_fa_confirmed=True, is_approved=True, **extra,
    )


class AgendaTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('seed_modules')
        cls.org = Organization.objects.create(title='A')
        cls.other = Organization.objects.create(title='B')
        cls.today = timezone.localdate()
        cls.user = make_user('user', cls.org, birth_date=datetime.date(1990, cls.today.month, 1))
        cls.colleague = make_user('colleague', cls.org, birth_date=datetime.date(1985, cls.today.month, 2))
        cls.foreign = make_user('foreign', cls.other, birth_date=datetime.date(1985, cls.today.month, 3))
        cls.admin = make_user('cadmin', cls.org)
        Module.objects.get(code='calendar').admin_users.add(cls.admin)

    def api(self, user):
        c = APIClient()
        c.force_authenticate(user)
        return c

    def test_calendar_module_is_not_public_and_hidden_from_users(self):
        module = Module.objects.get(code='calendar')
        self.assertFalse(module.is_public)
        codes = [m['url_endpoint'] for m in self.api(self.user).get('/api/modules/').json()]
        self.assertNotIn('teqvim', codes)
        self.assertIn('muracietler', codes)
        codes = [m['url_endpoint'] for m in self.api(self.admin).get('/api/modules/').json()]
        self.assertIn('teqvim', codes)

    def test_regular_user_cannot_write_entries(self):
        res = self.api(self.user).post('/api/agenda/entries/', {
            'date': str(self.today), 'kind': 'holiday', 'title': 'X'}, format='json')
        self.assertEqual(res.status_code, 403)

    def test_calendar_admin_creates_and_everyone_sees_all_kinds(self):
        admin = self.api(self.admin)
        for kind in ('holiday', 'mourning', 'significant'):
            res = admin.post('/api/agenda/entries/', {
                'date': str(self.today), 'kind': kind, 'title': kind}, format='json')
            self.assertEqual(res.status_code, 201, res.content)
        res = self.api(self.user).get(f'/api/agenda/calendar/?year={self.today.year}&month={self.today.month}')
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual({e['kind'] for e in data['entries']}, {'holiday', 'mourning', 'significant'})
        self.assertEqual(data['today'], str(self.today))
        self.assertFalse(data['can_manage'])
        names = {b['name'] for b in data['birthdays']}
        self.assertEqual(names, {'User Test', 'Colleague Test'})  # başqa qurumun işçisi görünmür

    def test_org_scoped_entry_hidden_from_other_org(self):
        CalendarEntry.objects.create(date=self.today, kind='holiday', title='Yalnız B', organization=self.other)
        res = self.api(self.user).get(f'/api/agenda/calendar/?year={self.today.year}&month={self.today.month}')
        self.assertEqual(res.json()['entries'], [])

    def test_bad_month(self):
        res = self.api(self.user).get('/api/agenda/calendar/?year=2026&month=13')
        self.assertEqual(res.status_code, 400)

    def test_feed_has_type_tags(self):
        NewsPost.objects.create(title='Xəbər başlığı', post_type='news')
        NewsPost.objects.create(title='Elan başlığı', post_type='announcement')
        res = self.api(self.user).get('/api/agenda/feed/')
        self.assertEqual(res.status_code, 200)
        labels = {i['title']: i['type_label'] for i in res.json()}
        self.assertEqual(labels['Xəbər başlığı'], 'Xəbər')
        self.assertEqual(labels['Elan başlığı'], 'Elan')
