from django.db.models import Q
from rest_framework.permissions import BasePermission

from authentication.permissions import HasSystemAccess
from core.models import Module, SubModule
from core.permissions import ModuleAccessPermission

RISK_MODULE_CODE = 'risk'
RCSA_SUB_MODULE_CODE = 'rcsa'


def is_validator(user):
    """
    2-ci Müdafiə Xətti (İnfotəh Validator): Risk modulunun və ya «RCSA» alt-modulunun TƏYİN EDİLMİŞ admini.
    Superuser avtomatik validator DEYİL (TT: Platform Admin risk ballarını, qiymətləndirmələri, validasiya
    statuslarını redaktə edə bilməz).
    """
    if not user or not user.is_authenticated or not user.organization_id:
        return False
    return (
        Module.objects.filter(code=RISK_MODULE_CODE, admin_users=user).exists()
        or SubModule.objects.filter(module__code=RISK_MODULE_CODE, code=RCSA_SUB_MODULE_CODE, admin_users=user).exists()
    )


def can_manage_catalog(user):
    """Nəzarət kataloqu, risk-nəzarət əlaqələri və Excel yükləmə: validator və ya sistem inzibatçısı."""
    return bool(user and user.is_authenticated and (user.is_superuser or is_validator(user)))


def can_view_all(user):
    """Bütün qiymətləndirmələri görə bilənlər (rəhbərlik/auditor kimi yalnız oxumaq): validator, qurum admini, superuser."""
    return bool(user and user.is_authenticated and (user.is_superuser or user.is_org_admin or is_validator(user)))


def owns_any_control(user):
    from .models import Control
    return Control.objects.filter(owner=user, is_active=True).exists()


class RcsaPermission(ModuleAccessPermission):
    """HasSystemAccess + Risk modulunun «RCSA» alt-modulu (view-da module_code/sub_module_code təyin olunur)."""

    def has_permission(self, request, view):
        return HasSystemAccess().has_permission(request, view) and super().has_permission(request, view)
