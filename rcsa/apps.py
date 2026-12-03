from django.apps import AppConfig


class RcsaConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'rcsa'
    verbose_name = 'RCSA (Risk və nəzarətlərin özünüqiymətləndirilməsi)'

    def ready(self):
        from django.db.models.signals import post_save

        from risk.models import Risk

        # Reyestrə yeni risk əlavə olunanda açıq kampaniyada avtomatik RCSA kartı yaransın (UAT-01)
        post_save.connect(_on_risk_saved, sender=Risk, dispatch_uid='rcsa_auto_card_on_risk_created')


def _on_risk_saved(sender, instance, created, **kwargs):
    from . import services
    if created:
        services.on_risk_created(instance)
    else:
        services.sync_risk_snapshot(instance)   # açıq kampaniyada A/E/T cari reyestrlə eyni qalsın
