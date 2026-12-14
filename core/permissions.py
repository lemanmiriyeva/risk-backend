import logging
from django.db.models import Q
from rest_framework.permissions import BasePermission

from .models import Module, SubModule

logger = logging.getLogger('colored')

# Yalnız adminə (Module.admin_users) görünən modullar. Qurum admini modullara avtomatik
# giriş alsa da, bu modullarda admin deyilsə kart/menyu görünmür (məs. təqvim: yalnız
# bayram/hüzn/əlamətdar günləri daxil edən admin üçündür, işçilər təqvimi ana səhifədə görür).
ADMIN_ONLY_MODULE_CODES = ("calendar",)

# Yalnız baş admin (superuser) üçün modullar: hamının hərəkətləri burada göründüyü üçün
# qurum admini və modul admini də daxil olmaqla heç kimə görünmür.
SUPERUSER_ONLY_MODULE_CODES = ("activity_logs",)


def _hide_admin_only(qs, user):
    return qs.exclude(Q(code__in=ADMIN_ONLY_MODULE_CODES) & ~Q(admin_users=user))


def get_user_modules(user):
    if not user or not user.is_authenticated:
        return Module.objects.none()

    if user.is_superuser:
        return Module.objects.all()

    return _hide_admin_only(
        _get_user_modules_unfiltered(user).exclude(code__in=SUPERUSER_ONLY_MODULE_CODES).exclude(is_hidden=True), user)


def _get_user_modules_unfiltered(user):

    # "Hər kəsə açıq" (is_public) modullar bütün istifadəçilərə görünür.
    if getattr(user, "is_org_admin", False) and getattr(user, "organization_id", None):
        return Module.objects.filter(
            Q(is_public=True) | Q(permitted_users=user) | Q(permitted_organizations=user.organization_id)
            | Q(admin_users=user)
        ).distinct()

    # Modul admini (admin_users) Module.has_permission()-də olduğu kimi
    # permitted_users-da olmasa belə modula giriş əldə edir.
    return Module.objects.filter(Q(is_public=True) | Q(permitted_users=user) | Q(admin_users=user)).distinct()


def get_user_sub_modules(user, module=None):
    if not user or not user.is_authenticated:
        return SubModule.objects.none()

    permitted_module_ids = get_user_modules(user).values_list("id", flat=True)

    if user.is_superuser:
        qs = SubModule.objects.filter(module_id__in=permitted_module_ids)
    elif getattr(user, "is_org_admin", False) and getattr(user, "organization_id", None):
        qs = SubModule.objects.filter(
            Q(module__is_public=True, is_restricted=False)
            | Q(permitted_users=user) | Q(permitted_organizations=user.organization_id),
            module_id__in=permitted_module_ids,
        ).distinct()
    else:
        # Açıq modulun alt modulları (məhdud olanlar istisna) hamıya açıqdır;
        # əsas modulun admini isə bütün alt modullara girişə malikdir.
        qs = SubModule.objects.filter(
            Q(module__is_public=True, is_restricted=False)
            | Q(module__admin_users=user)
            | Q(permitted_users=user) | Q(admin_users=user),
            module_id__in=permitted_module_ids,
        ).distinct()

    if module is not None:
        qs = qs.filter(module=module)
    return qs


def is_module_admin(user, module_code):
    """
    Verilən `module_code`-lu modul üçün istifadəçinin "modul admini" (əlavə/redaktə
    səlahiyyətli) olub-olmadığını yoxlayır (bax: Module.admin_users).

    Superuser həmişə True qaytarır. QEYD: `ModuleAccessPermission`-dan istifadə
    edən bütün app-lar (risk, inventory, operations, activity_logs) üçün bu,
    ARTIQ AVTOMATİK işləyir - Module.has_permission() və SubModule.has_permission()
    admin_users-ı özləri yoxlayır, ayrıca kod yazmağa ehtiyac yoxdur. Bu funksiya
    yalnız `ModuleAccessPermission` çərçivəsindən KƏNAR, xüsusi (custom) permission
    məntiqi lazım olan hallar üçün nəzərdə tutulub:

        from core.permissions import is_module_admin
        if is_module_admin(request.user, "risk"):
            return True
    """
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    try:
        module = Module.objects.get(code=module_code)
    except Module.DoesNotExist:
        return False
    return module.admin_users.filter(id=user.id).exists()


def is_sub_module_admin(user, module_code, sub_module_code):
    """
    İstifadəçinin konkret alt modulun admini olub-olmadığını yoxlayır
    (bax: SubModule.admin_users / SubModule.is_admin_user).

    Superuser və əsas modulun admini həmişə True alır. Bu sayədə eyni modulun
    alt modullarına FƏRQLİ adminlər təyin etmək mümkündür:

        is_sub_module_admin(user, "trainings", "training_materials")
    """
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    sub_module = (
        SubModule.objects.select_related("module")
        .filter(module__code=module_code, code=sub_module_code)
        .first()
    )
    if not sub_module:
        return False
    return sub_module.is_admin_user(user)


def user_has_any_module_access(user):
    if get_user_modules(user).exists():
        return True
    return get_user_sub_modules(user).exists()


def get_module_permissions(user):
    modules = get_user_modules(user)
    sub_modules_by_module = {}
    for sub in get_user_sub_modules(user).select_related("module"):
        sub_modules_by_module.setdefault(sub.module_id, []).append({
            "id": sub.id,
            "title": sub.title,
            "url_endpoint": sub.url_endpoint,
        })

    return [
        {
            "id": module.id,
            "title": module.title,
            "url_endpoint": module.url_endpoint,
            "sub_modules": sub_modules_by_module.get(module.id, []),
        }
        for module in modules
    ]


class ModuleAccessPermission(BasePermission):

    def has_permission(self, request, view):
        if not request.user.is_authenticated:
            return False

        module_code = getattr(view, 'module_code', None)
        if not module_code:
            return False

        try:
            module = Module.objects.get(code=module_code)
        except Module.DoesNotExist:
            logger.error(f"Module code='{module_code}' does not exist.")
            return False

        required_codes = self._resolve_required_sub_module_codes(view)

        if not required_codes:
            # heç bir submodul tələbi yoxdursa - sadəcə modula icazə kifayətdir
            return module.has_permission(request.user)

        for code in required_codes:
            try:
                sub_module = SubModule.objects.get(module=module, code=code)
            except SubModule.DoesNotExist:
                logger.error(f"SubModule code='{code}' does not exist under '{module_code}'.")
                continue
            if sub_module.has_permission(request.user):
                return True   # HƏR HANSI BİRİNƏ icazə varsa kifayətdir

        return False

    def _resolve_required_sub_module_codes(self, view):
        action = getattr(view, 'action', None)

        action_map = getattr(view, 'action_sub_module_codes', None)
        if action_map and action in action_map:
            return action_map[action]

        codes = getattr(view, 'sub_module_codes', None)
        if codes:
            return codes

        single = getattr(view, 'sub_module_code', None)
        if single:
            return [single]

        return []

class IsOrgAdmin(BasePermission):
    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        return bool(user.is_superuser or user.is_org_admin)


class IsSuperUserOnly(BasePermission):
    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and user.is_superuser)


def get_managed_organization(request):
    user = request.user
    if not user or not user.is_authenticated:
        return None

    if user.is_superuser:
        org_id = request.query_params.get("organization") or request.data.get("organization")
        if not org_id:
            return None
        from authentication.models import Organization
        return Organization.objects.filter(id=org_id).first()

    if user.is_org_admin:
        return user.organization

    return None


def get_scoped_user(request, id):
    from rest_framework.response import Response
    from rest_framework.status import HTTP_400_BAD_REQUEST, HTTP_403_FORBIDDEN, HTTP_404_NOT_FOUND
    from authentication.models import User

    requester = request.user
    user = User.objects.filter(id=id).first()
    if not user:
        return None, Response({"detail": "İstifadəçi tapılmadı."}, status=HTTP_404_NOT_FOUND)

    if requester.is_superuser:
        return user, None

    if requester.is_org_admin:
        organization = get_managed_organization(request)
        if not organization:
            return None, Response({"detail": "İdarə etdiyiniz qurum təyin edilə bilmədi."}, status=HTTP_400_BAD_REQUEST)
        if user.organization_id != organization.id:
            return None, Response({"detail": "Bu istifadəçi sizin qurumunuza aid deyil."}, status=HTTP_403_FORBIDDEN)
        return user, None

    return None, Response({"detail": "İcazəniz yoxdur."}, status=HTTP_403_FORBIDDEN)