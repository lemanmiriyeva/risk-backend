"""2FA bərpası: "Kodu əldə edə bilmirəm" -> e-poçta QR -> QR skan olunanda 2FA sıfırlanır.

QR yalnız saytın bir səhifəsinə (`/2fa-sifirlama?token=...`) aparan ünvanı kodlayır; e-poçtda
kliklənən link yoxdur (poçt skanerləri linkləri avtomatik açıb tokeni "yandıra" bilər).
Token birdəfəlikdir, qısa müddətlidir və bazada yalnız hash-i saxlanılır.
"""
import hashlib
import io
import logging
import secrets
from datetime import timedelta
from email.mime.image import MIMEImage
from urllib.parse import quote

import qrcode
from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.utils import timezone
from django.utils.html import escape

from .models import TwoFAResetToken

logger = logging.getLogger('colored')

TOKEN_TTL = timedelta(minutes=15)
RESEND_COOLDOWN = timedelta(seconds=60)
RESET_PAGE_PATH = '/2fa-sifirlama'


def _hash(token):
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def frontend_base_url(request=None):
    url = (getattr(settings, 'FRONTEND_BASE_URL', '') or '').rstrip('/')
    if not url and request is not None:
        url = (request.META.get('HTTP_ORIGIN') or '').rstrip('/')
    return url


def issue_token(user):
    """Yeni token yaradır (köhnə aktivlər ləğv olunur). Cooldown içindədirsə None qaytarır."""
    now = timezone.now()
    last = user.two_fa_reset_tokens.order_by('-created_at').first()
    if last and not last.used_at and now - last.created_at < RESEND_COOLDOWN:
        return None
    user.two_fa_reset_tokens.filter(used_at__isnull=True).update(used_at=now)
    raw = secrets.token_urlsafe(32)
    TwoFAResetToken.objects.create(user=user, token_hash=_hash(raw), expires_at=now + TOKEN_TTL)
    return raw


def _qr_png(data):
    img = qrcode.make(data, box_size=8, border=2)
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


def send_reset_qr_email(user, token, base_url):
    if not user.email:
        raise ValueError('İstifadəçinin e-poçt ünvanı yoxdur')
    if not base_url:
        raise ValueError('FRONTEND_BASE_URL təyin olunmayıb: QR üçün sayt ünvanı bilinmir')
    reset_url = f"{base_url}{RESET_PAGE_PATH}?token={quote(token)}"
    minutes = int(TOKEN_TTL.total_seconds() // 60)
    name = escape(user.name or user.username)
    text = (
        f"Salam {user.name or user.username},\n\n"
        f"Hesabınız üçün iki mərhələli autentifikasiya (2FA) sıfırlanması istənilib.\n"
        f"E-poçtdakı QR kodu telefonunuzun kamerası ilə oxudun: 2FA sıfırlanacaq və sayt giriş "
        f"səhifəsini açacaq. Daxil olduqdan sonra sizə yeni QR kod təqdim ediləcək.\n\n"
        f"QR kod {minutes} dəqiqə ərzində və yalnız bir dəfə işləyir.\n"
        f"QR kod görünmürsə, e-poçtun şəkillərini aktiv edin.\n\n"
        f"Əgər bu sorğunu siz göndərməmisinizsə, QR kodu oxutmayın və sistem administratoru ilə əlaqə saxlayın."
    )
    html = (
        f'<div style="font-family:Arial,sans-serif;max-width:520px;color:#1a1a1a">'
        f'<p>Salam {name},</p>'
        f'<p>Hesabınız üçün iki mərhələli autentifikasiya (2FA) sıfırlanması istənilib.</p>'
        f'<p>Aşağıdakı QR kodu telefonunuzun kamerası ilə oxudun: <b>2FA sıfırlanacaq</b> və sayt '
        f'giriş səhifəsini açacaq. Daxil olduqdan sonra sizə yeni QR kod təqdim ediləcək.</p>'
        f'<p style="text-align:center;margin:24px 0"><img src="cid:twofa_qr" width="220" height="220" alt="2FA sıfırlama QR kodu"></p>'
        f'<p style="font-size:13px;color:#555">QR kod {minutes} dəqiqə ərzində və yalnız bir dəfə işləyir.</p>'
        f'<p style="font-size:13px;color:#555">Əgər bu sorğunu siz göndərməmisinizsə, QR kodu oxutmayın '
        f'və sistem administratoru ilə əlaqə saxlayın.</p></div>'
    )
    msg = EmailMultiAlternatives(
        subject='2FA sıfırlama: QR kod',
        body=text,
        from_email=getattr(settings, 'DEFAULT_FROM_EMAIL', None) or settings.EMAIL_HOST_USER,
        to=[user.email],
    )
    msg.mixed_subtype = 'related'
    msg.attach_alternative(html, 'text/html')
    image = MIMEImage(_qr_png(reset_url), _subtype='png')
    image.add_header('Content-ID', '<twofa_qr>')
    image.add_header('Content-Disposition', 'inline', filename='2fa-reset-qr.png')
    msg.attach(image)
    msg.send(fail_silently=False)


@transaction.atomic
def consume_token(raw):
    """Tokeni yoxlayıb istifadə edir və 2FA-nı sıfırlayır. Uğurludursa istifadəçini qaytarır."""
    if not raw or len(raw) > 200:
        return None
    row = (TwoFAResetToken.objects.select_for_update().select_related('user')
           .filter(token_hash=_hash(raw)).first())
    now = timezone.now()
    if not row or row.used_at or row.expires_at < now or not row.user.is_active:
        return None
    row.used_at = now
    row.save(update_fields=['used_at'])
    user = row.user
    user.two_fa_secret = None
    user.two_fa_confirmed = False
    user.save(update_fields=['two_fa_secret', 'two_fa_confirmed'])
    user.two_fa_reset_tokens.filter(used_at__isnull=True).update(used_at=now)
    logger.info(f"consume_token - {user.username} üçün 2FA QR vasitəsilə sıfırlandı")
    return user
