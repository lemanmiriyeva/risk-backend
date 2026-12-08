from django.apps import AppConfig


class MealsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'meals'
    verbose_name = 'Gündəlik yemək menyusu'

    def ready(self):
        from django.db.models.signals import post_save

        from authentication.models import Organization

        post_save.connect(_open_module_to_new_org, sender=Organization, dispatch_uid='meals_open_module_to_new_org')


def _open_module_to_new_org(sender, instance, created, **kwargs):
    """Yeni qurum yaranan kimi Yemək modulu ona da bağlanır (menyu admini təyin edilə bilsin)."""
    if not created:
        return
    from core.models import Module
    module = Module.objects.filter(code='meals').first()
    if module:
        module.permitted_organizations.add(instance)
