from authentication.models import Department
from authentication.permissions import HasSystemAccess
from core.permissions import ModuleAccessPermission, is_module_admin

MEALS_MODULE_CODE = 'meals'


class MealsPermission(ModuleAccessPermission):
    """HasSystemAccess + 'meals' modulu (hər kəsə açıqdır)."""

    def has_permission(self, request, view):
        return HasSystemAccess().has_permission(request, view) and super().has_permission(request, view)


def is_menu_admin(user):
    """Menyunu yazan / hesabatı görən admin: Module.admin_users (və ya superuser)."""
    return bool(user and user.is_authenticated and is_module_admin(user, MEALS_MODULE_CODE))


def is_department_head(user):
    """Struktur bölmə rəhbəri: bölmənin rəhbəri (Department.manager) və ya rəhbər vəzifəli (Role.is_manager_role) əməkdaş."""
    if not user or not user.is_authenticated:
        return False
    if user.role_id and getattr(user.role, 'is_manager_role', False):
        return True
    return Department.objects.filter(manager=user).exists()
