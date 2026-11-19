from django.apps import AppConfig


class AgendaConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'agenda'

    def ready(self):
        from django.db.models.signals import post_save

        from authentication.models import Organization

        post_save.connect(_open_calendar_module_to_new_org, sender=Organization,
                          dispatch_uid='agenda_open_module_to_new_org')


def _open_calendar_module_to_new_org(sender, instance, created, **kwargs):
    """Yeni qurum yaranan kimi Təqvim modulu ona da bağlanır (təqvim admini təyin edilə bilsin)."""
    if not created:
        return
    from core.models import Module
    module = Module.objects.filter(code='calendar').first()
    if module:
        module.permitted_organizations.add(instance)
