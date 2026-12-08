import datetime as dt
import io
from contextlib import contextmanager
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone
from openpyxl import Workbook, load_workbook
from rest_framework.test import APIClient, APITestCase

from authentication.models import Department, Organization, Role, User
from core.models import Module
from notifications.models import Notification

from . import services
from .models import MealResponse, MenuComment, MenuDay, MenuItem

BAKU = timezone.get_default_timezone()


def at(year, month, day, hour=10, minute=0):
    return timezone.make_aware(dt.datetime(year, month, day, hour, minute), BAKU)


@contextmanager
def clock(moment):
    """Sistem vaxtını dondurur (cavab vermə son vaxtı testləri üçün)."""
    with mock.patch('django.utils.timezone.now', return_value=moment):
        yield


def make_user(username, org=None, **extra):
    return User.objects.create_user(
        username=username, email=f'{username}@example.az', password='x', firstname=username.title(), lastname='Test',
        organization=org, two_fa_confirmed=True, is_approved=True, **extra,
    )


ITEMS = [
    {'category': 'soup', 'name': 'Mərci şorbası', 'calories': 180, 'is_vegetarian': True},
    {'category': 'main', 'name': 'Toyuq plov', 'calories': 620, 'allergens': 'qlüten'},
    {'category': 'salad', 'name': 'Mövsüm salatı', 'calories': 90, 'is_vegetarian': True},
]

# Çərşənbə axşamı, 2030-05-14 / menyu: çərşənbə 2030-05-15; son cavab vaxtı = 14.05 saat 15:00
TODAY = (2030, 5, 14)
MENU_DATE = dt.date(2030, 5, 15)


class MealsBase(APITestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('seed_modules')
        cls.org = Organization.objects.create(title='A')
        cls.other = Organization.objects.create(title='B')
        cls.dept_x = Department.objects.create(title='IT şöbəsi', organization=cls.org)
        cls.dept_y = Department.objects.create(title='Maliyyə şöbəsi', organization=cls.org)
        cls.head_role = Role.objects.create(title='Sektor müdiri', department=cls.dept_y, order=4, is_manager_role=True)
        cls.admin = make_user('admin', cls.org, department=cls.dept_x)
        Module.objects.get(code='meals').admin_users.add(cls.admin)
        cls.head = make_user('head', cls.org, department=cls.dept_x)
        cls.dept_x.manager = cls.head
        cls.dept_x.save()
        cls.head2 = make_user('head2', cls.org, department=cls.dept_y, role=cls.head_role)
        cls.emp1 = make_user('emp1', cls.org, department=cls.dept_x)
        cls.emp2 = make_user('emp2', cls.org, department=cls.dept_x)
        cls.emp3 = make_user('emp3', cls.org, department=cls.dept_y)
        cls.inactive = make_user('inactive', cls.org, is_active=False)
        cls.pending = User.objects.create_user(username='pending', email='p@example.az', password='x', organization=cls.org, is_approved=False)
        cls.foreign = make_user('foreign', cls.other)
        cls.foreign_admin = make_user('fadmin', cls.other)
        Module.objects.get(code='meals').admin_users.add(cls.foreign_admin)
        cls.superuser = make_user('root', cls.org, is_superuser=True)
        cls.day = cls.make_day(MENU_DATE)

    @classmethod
    def make_day(cls, d, org=None, items=ITEMS):
        day = MenuDay.objects.create(organization=org or cls.org, date=d, created_by=cls.admin)
        for i, it in enumerate(items):
            MenuItem.objects.create(menu_day=day, order=i, **it)
        return day

    def api(self, user):
        c = APIClient()
        c.force_authenticate(user)
        return c

    def respond(self, user, day, value):
        return self.api(user).put(f'/api/meals/days/{day.id}/response/', {'will_eat': value}, format='json')

    def eve(self, hour=10, minute=0):
        return at(*TODAY, hour, minute)


class ModuleTests(MealsBase):
    def test_module_is_public_attached_and_visible(self):
        m = Module.objects.get(code='meals')
        self.assertEqual((m.is_public, m.url_endpoint), (True, 'yemek'))
        self.assertTrue(m.permitted_organizations.filter(id=self.org.id).exists())
        self.assertIn('yemek', [x['url_endpoint'] for x in self.api(self.emp1).get('/api/modules/').json()])

    def test_new_org_gets_module(self):
        o = Organization.objects.create(title='Yeni')
        self.assertTrue(Module.objects.get(code='meals').permitted_organizations.filter(id=o.id).exists())

    def test_listed_in_module_permissions_for_org_admin(self):
        oa = make_user('orgadmin', self.org, is_org_admin=True)
        res = self.api(oa).get('/api/organization/module-access/')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertIn('Yemək menyusu', [m['title'] for m in res.json()['modules']])

    def test_requires_authentication(self):
        self.assertIn(APIClient().get('/api/meals/week/').status_code, (401, 403))


class RespondTests(MealsBase):
    def test_can_answer_one_day_before_until_cutoff(self):
        with clock(self.eve(14, 59)):
            self.assertEqual(self.respond(self.emp1, self.day, True).status_code, 200)
        r = MealResponse.objects.get(menu_day=self.day, user=self.emp1)
        self.assertTrue(r.will_eat)

    def test_cutoff_boundary_and_after(self):
        with clock(self.eve(15, 0)):
            res = self.respond(self.emp1, self.day, True)
        self.assertEqual(res.status_code, 409)
        self.assertIn('15:00', res.json()['detail'])
        with clock(at(2030, 5, 15, 9)):                       # menyu günü səhər
            self.assertEqual(self.respond(self.emp1, self.day, True).status_code, 409)
        self.assertFalse(MealResponse.objects.exists())

    def test_toggle_updates_instead_of_duplicating(self):
        with clock(self.eve()):
            self.respond(self.emp1, self.day, True)
            res = self.respond(self.emp1, self.day, False)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(MealResponse.objects.filter(user=self.emp1).count(), 1)
        self.assertFalse(MealResponse.objects.get(user=self.emp1).will_eat)

    def test_cannot_change_after_cutoff(self):
        with clock(self.eve()):
            self.respond(self.emp1, self.day, True)
        with clock(self.eve(16)):
            self.assertEqual(self.respond(self.emp1, self.day, False).status_code, 409)
            self.assertEqual(self.api(self.emp1).delete(f'/api/meals/days/{self.day.id}/response/').status_code, 409)
        self.assertTrue(MealResponse.objects.get(user=self.emp1).will_eat)

    def test_clear_response_before_cutoff(self):
        with clock(self.eve()):
            self.respond(self.emp1, self.day, True)
            self.assertEqual(self.api(self.emp1).delete(f'/api/meals/days/{self.day.id}/response/').status_code, 200)
        self.assertFalse(MealResponse.objects.exists())

    def test_invalid_values_rejected(self):
        with clock(self.eve()):
            for bad in ('true', 1, None, 'yes'):
                self.assertEqual(self.respond(self.emp1, self.day, bad).status_code, 400, bad)

    def test_other_organization_cannot_answer(self):
        with clock(self.eve()):
            self.assertEqual(self.respond(self.foreign, self.day, True).status_code, 404)

    def test_bulk_respond_skips_closed_days(self):
        d2 = self.make_day(dt.date(2030, 5, 16))
        d3 = self.make_day(dt.date(2030, 5, 14))              # artıq bağlanıb (dünən 15:00)
        with clock(self.eve()):
            res = self.api(self.emp1).post('/api/meals/respond/', {'day_ids': [self.day.id, d2.id, d3.id, 99999], 'will_eat': False}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        body = res.json()
        self.assertEqual(sorted(body['done']), sorted([self.day.id, d2.id]))
        self.assertEqual(sorted(body['skipped']), sorted([d3.id, 99999]))
        self.assertEqual(MealResponse.objects.filter(user=self.emp1, will_eat=False).count(), 2)

    @override_settings(MEALS_CUTOFF_HOUR=9)
    def test_cutoff_hour_is_configurable(self):
        with clock(self.eve(9, 30)):
            self.assertEqual(self.respond(self.emp1, self.day, True).status_code, 409)
        with clock(self.eve(8, 59)):
            self.assertEqual(self.respond(self.emp1, self.day, True).status_code, 200)


class WeekTests(MealsBase):
    def get_week(self, user, start=None, moment=None):
        with clock(moment or self.eve()):
            return self.api(user).get('/api/meals/week/' + (f'?start={start}' if start else ''))

    def test_week_structure_and_placeholders(self):
        res = self.get_week(self.emp1)
        self.assertEqual(res.status_code, 200, res.content)
        data = res.json()
        self.assertEqual((data['start'], data['end'], data['today']), ('2030-05-13', '2030-05-19', '2030-05-14'))
        self.assertEqual(len(data['days']), 7)
        by_date = {d['date']: d for d in data['days']}
        self.assertFalse(by_date['2030-05-13']['has_menu'])
        self.assertTrue(by_date['2030-05-14']['is_today'])
        wed = by_date['2030-05-15']
        self.assertTrue(wed['has_menu'] and wed['can_respond'])
        self.assertEqual([i['name'] for i in wed['items']], ['Mərci şorbası', 'Toyuq plov', 'Mövsüm salatı'])
        self.assertEqual(wed['items'][0]['category_display'], 'Şorba')
        self.assertIsNone(wed['my_response'])

    def test_any_date_maps_to_its_monday(self):
        self.assertEqual(self.get_week(self.emp1, '2030-05-18').json()['start'], '2030-05-13')
        self.assertEqual(self.get_week(self.emp1, 'xxx').status_code, 400)

    def test_can_respond_flag_closes_after_cutoff(self):
        wed = lambda r: next(d for d in r.json()['days'] if d['date'] == '2030-05-15')
        self.assertTrue(wed(self.get_week(self.emp1, moment=self.eve(14, 59)))['can_respond'])
        self.assertFalse(wed(self.get_week(self.emp1, moment=self.eve(15, 0)))['can_respond'])

    def test_counts_and_my_response(self):
        with clock(self.eve()):
            self.respond(self.emp1, self.day, True)
            self.respond(self.emp2, self.day, True)
            self.respond(self.emp3, self.day, False)
        data = self.get_week(self.emp1).json()
        wed = next(d for d in data['days'] if d['date'] == '2030-05-15')
        total = User.objects.filter(organization=self.org, is_active=True, is_approved=True).count()
        self.assertEqual(wed['counts'], {'eat': 2, 'skip': 1, 'no_answer': total - 3, 'total': total})
        self.assertTrue(wed['my_response'])
        self.assertFalse(next(d for d in self.get_week(self.emp3).json()['days'] if d['date'] == '2030-05-15')['my_response'])

    def test_inactive_and_unapproved_users_are_not_counted(self):
        wed = next(d for d in self.get_week(self.emp1).json()['days'] if d['date'] == '2030-05-15')
        active = User.objects.filter(organization=self.org, is_active=True, is_approved=True).count()
        everyone = User.objects.filter(organization=self.org).count()
        self.assertEqual(everyone - active, 2)                    # inactive + pending
        self.assertEqual(wed['counts']['total'], active)
        self.assertEqual(wed['counts']['no_answer'], active)

    def test_flags_for_roles(self):
        self.assertEqual((self.get_week(self.emp1).json()['is_admin'], self.get_week(self.emp1).json()['can_comment']), (False, False))
        self.assertTrue(self.get_week(self.admin).json()['is_admin'])
        self.assertTrue(self.get_week(self.head).json()['can_comment'])
        self.assertTrue(self.get_week(self.head2).json()['can_comment'])

    def test_next_pending_banner(self):
        self.assertEqual(self.get_week(self.emp1).json()['next_pending']['id'], self.day.id)
        with clock(self.eve()):
            self.respond(self.emp1, self.day, True)
        self.assertIsNone(self.get_week(self.emp1).json()['next_pending'])
        self.assertIsNone(self.get_week(self.emp2, moment=self.eve(16)).json()['next_pending'])

    def test_organization_isolation(self):
        self.make_day(dt.date(2030, 5, 16), org=self.other)
        data = self.get_week(self.emp1).json()
        self.assertEqual([d['date'] for d in data['days'] if d['has_menu']], ['2030-05-15'])

    def test_savings_counts_past_skips_this_month(self):
        past = self.make_day(dt.date(2030, 5, 7))
        MealResponse.objects.create(menu_day=past, user=self.emp1, will_eat=False)
        MealResponse.objects.create(menu_day=past, user=self.emp2, will_eat=False)
        MealResponse.objects.create(menu_day=past, user=self.emp3, will_eat=True)
        old = self.make_day(dt.date(2030, 4, 30))
        MealResponse.objects.create(menu_day=old, user=self.emp1, will_eat=False)
        sv = self.get_week(self.emp1).json()['savings']
        self.assertEqual((sv['my_skipped'], sv['org_skipped']), (1, 2))


class CommentTests(MealsBase):
    def post(self, user, body, day=None):
        return self.api(user).post(f'/api/meals/days/{(day or self.day).id}/comments/', {'body': body}, format='json')

    def test_only_department_heads_can_write(self):
        self.assertEqual(self.post(self.head, 'Şorba duzsuz idi').status_code, 201)         # Department.manager
        self.assertEqual(self.post(self.head2, 'Plov əla idi').status_code, 201)            # Role.is_manager_role
        for u in (self.emp1, self.emp3, self.admin, self.superuser):
            res = self.post(u, 'şərh')
            self.assertEqual(res.status_code, 403, u.username)
            self.assertIn('rəhbər', res.json()['detail'])
        self.assertEqual(MenuComment.objects.count(), 2)

    def test_validation(self):
        self.assertEqual(self.post(self.head, '   ').status_code, 400)
        self.assertEqual(self.post(self.head, 'x' * 1001).status_code, 400)
        self.assertEqual(self.post(self.head, 'x' * 1000).status_code, 201)

    def test_everyone_in_org_can_read_with_flags(self):
        self.post(self.head, 'Əla idi')
        res = self.api(self.emp1).get(f'/api/meals/days/{self.day.id}/comments/').json()
        self.assertEqual((res['can_comment'], len(res['comments'])), (False, 1))
        self.assertEqual(res['comments'][0]['author']['full_name'], 'Head Test')
        self.assertFalse(res['comments'][0]['can_delete'])
        self.assertTrue(self.api(self.head).get(f'/api/meals/days/{self.day.id}/comments/').json()['can_comment'])
        self.assertEqual(self.api(self.foreign).get(f'/api/meals/days/{self.day.id}/comments/').status_code, 404)
        self.assertEqual(self.post(self.foreign, 'x').status_code, 404)

    def test_delete_rules(self):
        cid = self.post(self.head, 'Salam').json()['id']
        self.assertEqual(self.api(self.emp1).delete(f'/api/meals/comments/{cid}/').status_code, 403)
        self.assertEqual(self.api(self.head2).delete(f'/api/meals/comments/{cid}/').status_code, 403)
        self.assertEqual(self.api(self.foreign_admin).delete(f'/api/meals/comments/{cid}/').status_code, 404)
        self.assertEqual(self.api(self.head).delete(f'/api/meals/comments/{cid}/').status_code, 204)
        cid = self.post(self.head, 'Yenə').json()['id']
        self.assertEqual(self.api(self.admin).delete(f'/api/meals/comments/{cid}/').status_code, 204)

    def test_admin_is_notified_on_new_comment(self):
        self.post(self.head, 'Sabah menyuda dəyişiklik lazımdır')
        n = Notification.objects.get(recipient=self.admin)
        self.assertIn('Menyuya yeni şərh', n.title)
        self.assertEqual(n.link, '/yemek')
        self.assertFalse(Notification.objects.filter(recipient=self.head).exists())

    def test_comments_allowed_on_past_days_for_feedback(self):
        past = self.make_day(dt.date(2020, 1, 6))
        self.assertEqual(self.post(self.head, 'Dünənki yemək soyuq idi', past).status_code, 201)

    def test_comment_count_in_week(self):
        self.post(self.head, 'a')
        self.post(self.head2, 'b')
        with clock(self.eve()):
            wed = next(d for d in self.api(self.emp1).get('/api/meals/week/').json()['days'] if d['date'] == '2030-05-15')
        self.assertEqual(wed['comment_count'], 2)


class AdminTests(MealsBase):
    def create(self, user, d='2030-05-20', items=ITEMS, note=''):
        return self.api(user).post('/api/meals/days/', {'date': d, 'items': items, 'note': note}, format='json')

    def test_only_menu_admin_can_manage(self):
        with clock(self.eve()):
            for u in (self.emp1, self.head, self.head2):
                self.assertEqual(self.create(u).status_code, 403, u.username)
                self.assertEqual(self.api(u).delete(f'/api/meals/days/{self.day.id}/').status_code, 403)
                self.assertEqual(self.api(u).get('/api/meals/admin/report/').status_code, 403)
            self.assertEqual(self.create(self.admin).status_code, 201)
            self.assertEqual(self.create(self.superuser, '2030-05-21').status_code, 201)

    def test_create_then_same_date_updates_and_keeps_responses(self):
        with clock(self.eve()):
            self.respond(self.emp1, self.day, True)
            res = self.api(self.admin).post('/api/meals/days/', {'date': '2030-05-15', 'items': [{'category': 'main', 'name': 'Dolma'}], 'note': 'Dəyişdi'}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.day.refresh_from_db()
        self.assertEqual((list(self.day.items.values_list('name', flat=True)), self.day.note), (['Dolma'], 'Dəyişdi'))
        self.assertEqual(MenuDay.objects.filter(date=MENU_DATE, organization=self.org).count(), 1)
        self.assertEqual(MealResponse.objects.filter(menu_day=self.day).count(), 1)

    def test_put_replaces_items(self):
        with clock(self.eve()):
            res = self.api(self.admin).put(f'/api/meals/days/{self.day.id}/', {'items': [{'category': 'soup', 'name': 'Xəşil'}, {'category': 'dessert', 'name': 'Paxlava', 'calories': 350}]}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual([i['name'] for i in res.json()['items']], ['Xəşil', 'Paxlava'])

    def test_validation(self):
        with clock(self.eve()):
            bad_items = [[], None, 'x', [{'name': ''}], [{'name': 'a', 'category': 'pizza'}], [{'name': 'a', 'calories': -1}],
                         [{'name': 'a', 'calories': 5001}], [{'name': 'a', 'calories': 2.5}], [{'name': 'a', 'calories': True}],
                         [{'name': 'a' * 151}], [{'name': f'y{i}'} for i in range(31)]]
            for items in bad_items:
                self.assertEqual(self.create(self.admin, items=items).status_code, 400, str(items)[:40])
            self.assertEqual(self.create(self.admin, d='bad').status_code, 400)
            self.assertEqual(self.create(self.admin, d='2030-05-13').status_code, 400)       # keçmiş
            self.assertEqual(self.create(self.admin, d='2030-05-14').status_code, 201)       # bu gün mümkündür
            self.assertEqual(self.create(self.admin, d='2030-05-22', items=[{'name': f'y{i}'} for i in range(30)]).status_code, 201)
        self.assertFalse(MenuDay.objects.filter(date=dt.date(2030, 5, 13)).exists())

    def test_default_category_is_main(self):
        with clock(self.eve()):
            res = self.create(self.admin, items=[{'name': 'Kabab'}])
        self.assertEqual(res.json()['items'][0]['category'], 'main')

    def test_organization_isolation(self):
        with clock(self.eve()):
            self.assertEqual(self.api(self.foreign_admin).get(f'/api/meals/days/{self.day.id}/').status_code, 404)
            self.assertEqual(self.api(self.foreign_admin).delete(f'/api/meals/days/{self.day.id}/').status_code, 404)
            self.create(self.foreign_admin)
        self.assertEqual(MenuDay.objects.filter(organization=self.other).count(), 1)
        self.assertEqual(MenuDay.objects.filter(organization=self.org).count(), 1)

    def test_delete_future_day_but_not_past(self):
        past = self.make_day(dt.date(2030, 5, 10))
        with clock(self.eve()):
            self.assertEqual(self.api(self.admin).delete(f'/api/meals/days/{past.id}/').status_code, 400)
            self.respond(self.emp1, self.day, True)
            self.assertEqual(self.api(self.admin).delete(f'/api/meals/days/{self.day.id}/').status_code, 204)
        self.assertFalse(MealResponse.objects.exists())

    def test_copy_day(self):
        existing = self.make_day(dt.date(2030, 5, 17))
        with clock(self.eve()):
            res = self.api(self.admin).post(f'/api/meals/days/{self.day.id}/copy/', {'dates': ['2030-05-16', '2030-05-17', '2030-05-13', '2030-05-15', '2030-05-16']}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()['created'], ['2030-05-16'])
        self.assertEqual(sorted(res.json()['skipped']), ['2030-05-13', '2030-05-15', '2030-05-17'])
        copied = MenuDay.objects.get(organization=self.org, date=dt.date(2030, 5, 16))
        self.assertEqual([i.name for i in copied.items.all()], ['Mərci şorbası', 'Toyuq plov', 'Mövsüm salatı'])
        self.assertEqual(existing.items.count(), 3)
        with clock(self.eve()):
            self.assertEqual(self.api(self.admin).post(f'/api/meals/days/{self.day.id}/copy/', {'dates': []}, format='json').status_code, 400)

    def test_report(self):
        with clock(self.eve()):
            self.respond(self.emp1, self.day, True)
            self.respond(self.head, self.day, True)
            self.respond(self.emp3, self.day, False)
            res = self.api(self.admin).get('/api/meals/admin/report/?date=2030-05-15')
        data = res.json()
        self.assertTrue(data['has_menu'])
        t = data['totals']
        self.assertEqual((t['eat'], t['skip']), (2, 1))
        self.assertEqual(t['eat'] + t['skip'] + t['no_answer'], t['total'])
        depts = {d['department']: d for d in data['departments']}
        self.assertEqual((depts['IT şöbəsi']['eat'], depts['Maliyyə şöbəsi']['skip']), (2, 1))
        self.assertEqual([p['full_name'] for p in data['people']['skip']], ['Emp3 Test'])
        self.assertEqual([p['full_name'] for p in data['people']['eat']], sorted(p['full_name'] for p in data['people']['eat']))
        self.assertNotIn('Inactive Test', [p['full_name'] for k in data['people'].values() for p in k])
        self.assertFalse(self.api(self.admin).get('/api/meals/admin/report/?date=2030-06-01').json()['has_menu'])

    def test_export_excel(self):
        evil = make_user('evil', self.org, department=self.dept_x)
        evil.firstname = '=HYPERLINK("http://x")'
        evil.save()
        with clock(self.eve()):
            self.respond(self.emp1, self.day, True)
            self.respond(evil, self.day, False)
            res = self.api(self.admin).get('/api/meals/admin/report/export/?from=2030-05-15&to=2030-05-15')
        self.assertEqual(res.status_code, 200)
        self.assertIn('attachment', res['Content-Disposition'])
        wb = load_workbook(io.BytesIO(res.content))
        self.assertEqual(wb.sheetnames, ['Xülasə', 'Siyahı'])
        row = [c.value for c in wb['Xülasə'][2]]
        self.assertEqual(row[0], '15.05.2030')
        self.assertIn('Toyuq plov', row[2])
        self.assertEqual((row[3], row[4]), (1, 1))
        cells = [c for r in wb['Siyahı'].iter_rows(min_row=2) for c in r if isinstance(c.value, str) and c.value.startswith('=')]
        self.assertTrue(cells and all(c.data_type == 's' for c in cells))
        answers = {r[2]: r[4] for r in wb['Siyahı'].iter_rows(min_row=2, values_only=True)}
        self.assertEqual(answers['Emp1 Test'], 'Yeyəcək')

    def test_export_range_limits_and_permission(self):
        self.assertEqual(self.api(self.emp1).get('/api/meals/admin/report/export/').status_code, 403)
        self.assertEqual(self.api(self.admin).get('/api/meals/admin/report/export/?from=2030-05-15&to=2030-05-01').status_code, 400)
        self.assertEqual(self.api(self.admin).get('/api/meals/admin/report/export/?from=2030-01-01&to=2030-12-31').status_code, 400)


def workbook_with(rows, headers=None):
    wb = load_workbook(io.BytesIO(__import__('meals.excel', fromlist=['x']).build_template()))
    ws = wb['Menyu']
    if headers:
        for i, h in enumerate(headers, start=1):
            ws.cell(row=1, column=i, value=h)
    for n, r in enumerate(rows, start=2):          # istifadəçi kimi 2-ci sətirdən yazır
        for c, v in enumerate(r, start=1):
            ws.cell(row=n, column=c, value=v)
    return wb


def upload(wb, name='menyu.xlsx'):
    buf = io.BytesIO()
    wb.save(buf)
    return SimpleUploadedFile(name, buf.getvalue())


class ExcelTests(MealsBase):
    def post_import(self, wb, user=None, dry=True):
        f = wb if isinstance(wb, SimpleUploadedFile) else upload(wb)
        with clock(self.eve()):
            return self.api(user or self.admin).post('/api/meals/admin/import/', {'file': f, 'dry_run': '1' if dry else '0'}, format='multipart')

    def test_template(self):
        self.assertEqual(self.api(self.emp1).get('/api/meals/admin/template/').status_code, 403)
        res = self.api(self.admin).get('/api/meals/admin/template/')
        self.assertEqual(res.status_code, 200)
        wb = load_workbook(io.BytesIO(res.content))
        self.assertEqual(wb.sheetnames, ['Təlimat', 'Menyu'])
        self.assertEqual([c.value for c in wb['Menyu'][1]][:3], ['Tarix (GG.AA.İİİİ) *', 'Kateqoriya *', 'Yeməyin adı *'])
        self.assertEqual({dv.type for dv in wb['Menyu'].data_validations.dataValidation}, {'list', 'whole'})

    def rows_ok(self):
        return [['20.05.2030', 'Şorba', 'Mərci şorbası', 180, 'Bəli', None, 'Bayram menyusu'],
                ['20.05.2030', 'Əsas yemək', 'Toyuq plov', 620, 'Xeyr', 'qlüten', None],
                [dt.datetime(2030, 5, 21), 'Salat', 'Mövsüm salatı', None, None, None, None],
                ['2030-05-15', 'Desert', 'Paxlava', 350, 'Xeyr', 'qoz', None]]

    def test_dry_run_saves_nothing(self):
        res = self.post_import(workbook_with(self.rows_ok()))
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()['summary'], {'days_created': 2, 'days_updated': 1, 'items': 4})
        self.assertEqual(MenuDay.objects.filter(organization=self.org).count(), 1)
        self.assertEqual(self.day.items.count(), 3)

    def test_commit_creates_and_replaces_keeping_responses(self):
        with clock(self.eve()):
            self.respond(self.emp1, self.day, True)
        res = self.post_import(workbook_with(self.rows_ok()), dry=False)
        self.assertEqual(res.status_code, 200, res.content)
        d20 = MenuDay.objects.get(organization=self.org, date=dt.date(2030, 5, 20))
        self.assertEqual(d20.note, 'Bayram menyusu')
        self.assertEqual([(i.category, i.name, i.calories, i.is_vegetarian, i.allergens) for i in d20.items.all()],
                         [('soup', 'Mərci şorbası', 180, True, ''), ('main', 'Toyuq plov', 620, False, 'qlüten')])
        self.assertTrue(MenuDay.objects.filter(organization=self.org, date=dt.date(2030, 5, 21)).exists())
        self.day.refresh_from_db()
        self.assertEqual(list(self.day.items.values_list('name', flat=True)), ['Paxlava'])
        self.assertEqual(MealResponse.objects.filter(menu_day=self.day, user=self.emp1).count(), 1)

    def test_row_validation_and_all_or_nothing(self):
        rows = self.rows_ok() + [
            ['01.01.2020', 'Şorba', 'Keçmiş', None, None, None, None],        # keçmiş
            ['bilinmir', 'Şorba', 'Tarix', None, None, None, None],           # tarix
            ['22.05.2030', 'Pizza', 'Kateqoriya', None, None, None, None],    # kateqoriya
            ['22.05.2030', 'Şorba', '', None, None, None, None],              # ad
            ['22.05.2030', 'Şorba', 'Kalori', 9999, None, None, None],        # kalori
            ['22.05.2030', 'Şorba', 'Kalori2', 'çox', None, None, None],
            ['22.05.2030', 'Şorba', 'Veg', None, 'bəlkə', None, None],        # vegetarian
        ]
        res = self.post_import(workbook_with(rows), dry=False)
        self.assertEqual(res.status_code, 400)
        errs = res.json()['errors']
        self.assertEqual({e['row'] for e in errs}, set(range(6, 13)))
        self.assertEqual(MenuDay.objects.filter(organization=self.org).count(), 1)

    def test_file_level_checks(self):
        post = lambda f: self.post_import(f)
        self.assertEqual(post(SimpleUploadedFile('a.csv', b'a,b')).status_code, 400)
        self.assertEqual(post(SimpleUploadedFile('a.xlsx', b'not zip')).status_code, 400)
        self.assertEqual(post(SimpleUploadedFile('a.xlsx', b'PK\x03\x04junk')).status_code, 400)
        self.assertEqual(post(SimpleUploadedFile('a.xlsx', b'PK\x03\x04' + b'0' * (2 * 1024 * 1024 + 5))).status_code, 400)
        wb = Workbook()
        wb.active.title = 'Başqa'
        self.assertIn('Menyu', post(upload(wb)).json()['errors'][0]['message'])
        self.assertIn('heç bir yemək', self.post_import(workbook_with([])).json()['errors'][0]['message'])
        self.assertIn('başlıqları', self.post_import(workbook_with([['x']], headers=['Yanlış'])).json()['errors'][0]['message'])

    def test_too_many_items_per_day(self):
        rows = [['25.05.2030', 'Əsas yemək', f'Yemək {i}', None, None, None, None] for i in range(31)]
        res = self.post_import(workbook_with(rows))
        self.assertEqual(res.status_code, 400)
        self.assertIn('30', res.json()['errors'][0]['message'])

    def test_only_admin(self):
        self.assertEqual(self.post_import(workbook_with(self.rows_ok()), user=self.emp1).status_code, 403)
        self.assertEqual(self.post_import(workbook_with(self.rows_ok()), user=self.head).status_code, 403)

    def test_import_goes_to_admins_organization(self):
        self.post_import(workbook_with(self.rows_ok()), user=self.foreign_admin, dry=False)
        self.assertTrue(MenuDay.objects.filter(organization=self.other, date=dt.date(2030, 5, 20)).exists())
        self.assertFalse(MenuDay.objects.filter(organization=self.org, date=dt.date(2030, 5, 20)).exists())


class ReminderTests(MealsBase):
    def test_reminds_only_unanswered_inside_3h_window_once(self):
        with clock(self.eve()):
            self.respond(self.emp1, self.day, True)
        with clock(self.eve(11, 0)):                      # son vaxta 4 saat - hələ tezdir
            self.assertEqual(services.send_reminders(), 0)
        with clock(self.eve(12, 30)):                     # son vaxta 2.5 saat
            sent = services.send_reminders()
            again = services.send_reminders()
        total = User.objects.filter(organization=self.org, is_active=True, is_approved=True).count()
        self.assertEqual(sent, total - 1)
        self.assertEqual(again, 0)
        self.assertFalse(Notification.objects.filter(recipient=self.emp1, related_app='meals').exists())
        self.assertTrue(Notification.objects.filter(recipient=self.emp2, related_app='meals', link='/yemek').exists())
        self.assertFalse(Notification.objects.filter(recipient=self.foreign).exists())
        with clock(self.eve(16)):                         # vaxt bitib
            self.assertEqual(services.send_reminders(), 0)

    def test_management_command(self):
        out = io.StringIO()
        with clock(self.eve(13, 0)):
            call_command('send_meal_reminders', stdout=out)
        self.assertIn('xatırlatma göndərildi', out.getvalue())
