from django.apps import AppConfig


class TicketsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'tickets'
    verbose_name = 'Müraciətlər (Ticket sistemi)'

    def ready(self):
        from django.db.models.signals import post_save

        from authentication.models import Organization

        post_save.connect(_open_tickets_module_to_new_org, sender=Organization,
                          dispatch_uid='tickets_open_module_to_new_org')


def _open_tickets_module_to_new_org(sender, instance, created, **kwargs):
    """Yeni qurum yaranan kimi Müraciətlər modulu ona da açılır (modul admini təyin edilə bilsin)."""
    if not created:
        return
    from core.models import Module
    module = Module.objects.filter(code='tickets').first()
    if module:
        module.permitted_organizations.add(instance)
