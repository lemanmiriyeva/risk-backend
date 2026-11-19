from rest_framework.permissions import SAFE_METHODS, BasePermission

from core.permissions import is_module_admin

CALENDAR_MODULE_CODE = 'calendar'


def can_manage_calendar(user):
    return bool(user and user.is_authenticated and is_module_admin(user, CALENDAR_MODULE_CODE))


class CalendarAdminPermission(BasePermission):
    """Oxumaq - hər giriş etmiş istifadəçi; yazmaq - yalnız təqvim modulunun admini (və superuser)."""

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if request.method in SAFE_METHODS:
            return True
        return can_manage_calendar(user)
