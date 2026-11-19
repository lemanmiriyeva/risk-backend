from django.db import migrations


def forwards(apps, schema_editor):
    """Təqvim modulu yaradılır (hamıya açıq DEYİL) və bütün qurumlara bağlanır ki, qurum adminləri
    \"Modul icazələri\" səhifəsində təqvim adminini təyin edə bilsin. Modulun özü yalnız adminə görünür."""
    Module = apps.get_model("core", "Module")
    Organization = apps.get_model("authentication", "Organization")
    module, _ = Module.objects.get_or_create(
        code="calendar",
        defaults={
            "title": "Təqvim",
            "description": "Bayram, hüzn və əlamətdar günlərin daxil edilməsi.",
            "url_endpoint": "teqvim",
            "is_public": False,
        },
    )
    module.permitted_organizations.add(*Organization.objects.all())


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0013_hamiya_acig_moduller"),
        ("authentication", "0015_twofa_reset_token"),
        ("agenda", "0001_initial"),
    ]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
