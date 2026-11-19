import re
from unittest import mock

from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from .models import User, TwoFAResetToken

URL_REQUEST = '/api/authentication/2fa/request-reset/'
URL_CONFIRM = '/api/authentication/2fa/reset-confirm/'


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
                   FRONTEND_BASE_URL='http://site.test', DEFAULT_FROM_EMAIL='mis@site.test')
class TwoFAResetQRTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username='ali', email='ali@site.test', password='Pass12345!', firstname='Ali', lastname='Aliyev')
        self.user.two_fa_secret = 'JBSWY3DPEHPK3PXP'
        self.user.two_fa_confirmed = True
        self.user.save()
        self.c = APIClient()

    def request_reset(self, password='Pass12345!'):
        return self.c.post(URL_REQUEST, {'username': 'ali', 'password': password}, format='json')

    def test_request_sends_qr_mail_but_does_not_reset_yet(self):
        r = self.request_reset()
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)
        msg = mail.outbox[0]
        self.assertEqual(msg.to, ['ali@site.test'])
        # QR şəkli əlavədədir, e-poçtda kliklənən link yoxdur
        self.assertTrue(any(a.get_content_type() == 'image/png' for a in msg.attachments if hasattr(a, 'get_content_type')))
        self.assertNotIn('http://site.test/2fa-sifirlama', msg.body)
        self.user.refresh_from_db()
        self.assertTrue(self.user.two_fa_confirmed)            # QR oxunana qədər 2FA qalır
        self.assertEqual(TwoFAResetToken.objects.filter(user=self.user, used_at__isnull=True).count(), 1)

    def test_wrong_password_sends_nothing(self):
        r = self.request_reset('yanlis')
        self.assertEqual(r.status_code, 200)                    # mövcudluğu ifşa etmir
        self.assertEqual(len(mail.outbox), 0)

    def test_cooldown_blocks_repeated_mails(self):
        self.request_reset(); self.request_reset()
        self.assertEqual(len(mail.outbox), 1)

    def _raw_token(self):
        captured = {}
        real = __import__('authentication.twofa_reset', fromlist=['x']).send_reset_qr_email

        def spy(user, token, base):
            captured['t'] = token
            captured['base'] = base
            return real(user, token, base)
        with mock.patch('authentication.views.twofa_reset.send_reset_qr_email', side_effect=spy):
            self.request_reset()
        return captured

    def test_confirm_resets_2fa_once(self):
        cap = self._raw_token()
        self.assertEqual(cap['base'], 'http://site.test')
        r = self.c.post(URL_CONFIRM, {'token': cap['t']}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.user.refresh_from_db()
        self.assertFalse(self.user.two_fa_confirmed)
        self.assertIsNone(self.user.two_fa_secret)
        # token birdəfəlikdir
        self.assertEqual(self.c.post(URL_CONFIRM, {'token': cap['t']}, format='json').status_code, 400)

    def test_invalid_and_expired_tokens_rejected(self):
        self.assertEqual(self.c.post(URL_CONFIRM, {'token': 'saxta'}, format='json').status_code, 400)
        self.assertEqual(self.c.post(URL_CONFIRM, {}, format='json').status_code, 400)
        cap = self._raw_token()
        TwoFAResetToken.objects.update(expires_at=timezone.now() - timezone.timedelta(minutes=1))
        self.assertEqual(self.c.post(URL_CONFIRM, {'token': cap['t']}, format='json').status_code, 400)
        self.user.refresh_from_db()
        self.assertTrue(self.user.two_fa_confirmed)

    def test_missing_frontend_url_sends_no_mail(self):
        with override_settings(FRONTEND_BASE_URL=''):
            r = self.request_reset()
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(mail.outbox), 0)
