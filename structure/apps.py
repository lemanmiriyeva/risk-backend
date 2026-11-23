from django.apps import AppConfig


class StructureConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'structure'

    def ready(self):
        from django.db.models.signals import post_save

        from authentication.models import Organization

        post_save.connect(_open_module_to_new_org, sender=Organization,
                          dispatch_uid='structure_open_module_to_new_org')


def _open_module_to_new_org(sender, instance, created, **kwargs):
    """Yeni qurum yaranan kimi Struktur modulu ona da bağlanır (modul admini təyin edilə bilsin)."""
    if not created:
        return
    from core.models import Module
    module = Module.objects.filter(code='structure').first()
    if module:
        module.permitted_organizations.add(instance)
