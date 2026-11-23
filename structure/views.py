from django.conf import settings
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from authentication.models import Department, Organization, User


def _image_url(request, user):
    if not user.image:
        return None
    if getattr(settings, 'BACKEND_BASE_URL', ''):
        return f'{settings.BACKEND_BASE_URL}{user.image.url}'
    return request.build_absolute_uri(user.image.url)


def _pick_organization(request):
    user = request.user
    org_id = request.query_params.get('organization')
    if user.is_superuser:
        if org_id:
            return Organization.objects.filter(id=org_id, is_active=True).first()
        if user.organization_id:
            return user.organization
        return Organization.objects.filter(is_active=True).order_by('id').first()
    return user.organization


class StructureView(APIView):
    """Təşkilati struktur: qurumun şöbələri (iyerarxiya) və əməkdaşları vəzifə sırası ilə.

    Hər giriş etmiş istifadəçi yalnız öz qurumunun strukturunu görür (superuser istənilən qurumu seçə bilər).
    Şəxsi telefon və FIN kimi həssas sahələr qaytarılmır.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        organization = _pick_organization(request)
        me = request.user
        payload = {
            'organization': {'id': organization.id, 'title': organization.title} if organization else None,
            'organizations': (
                list(Organization.objects.filter(is_active=True).order_by('title').values('id', 'title'))
                if me.is_superuser else []
            ),
            'me': {'user_id': me.id, 'department_id': me.department_id},
            'departments': [],
            'users': [],
        }
        if not organization:
            return Response(payload)

        departments = Department.objects.filter(organization=organization).order_by('order', 'title')
        payload['departments'] = [
            {'id': d.id, 'title': d.title, 'shortname': d.shortname, 'parent': d.parent_id, 'order': d.order,
             'manager': d.manager_id}
            for d in departments
        ]

        users = (User.objects.filter(organization=organization, is_active=True, is_approved=True)
                 .select_related('role', 'department'))
        # Vəzifə sırası ilə; vəzifəsizlər sonda (NULL sıralaması bazadan asılı olduğu üçün Python-da).
        users = sorted(users, key=lambda u: (u.role.order if u.role_id else 9999, u.role.title if u.role_id else '',
                                             u.firstname, u.lastname, u.id))
        for u in users:
            payload['users'].append({
                'id': u.id,
                'firstname': u.firstname,
                'lastname': u.lastname,
                'name': ' '.join(p for p in [u.firstname, u.lastname] if p) or u.username,
                'position': u.role.title if u.role_id else '',
                'role_order': u.role.order if u.role_id else 9999,
                'department': u.department_id,
                'email': u.email,
                'work_phone': u.work_phone_number or '',
                'birth_date': u.birth_date.isoformat() if u.birth_date else None,
                'image': _image_url(request, u),
            })
        return Response(payload)
