from django.db import migrations


def forwards(apps, schema_editor):
    """Yemək menyusu modulu yaradılır (hamıya açıq) və bütün qurumlara bağlanır ki, qurum adminləri
    «Modul icazələri» səhifəsində menyu adminini təyin edə bilsin."""
    Module = apps.get_model("core", "Module")
    Organization = apps.get_model("authentication", "Organization")
    module, _ = Module.objects.get_or_create(
        code="meals",
        defaults={
            "title": "Yemək menyusu",
            "description": "Gündəlik yemək menyusu, bir gün əvvəl «yeyəcəyəm / yeməyəcəyəm» cavabı.",
            "url_endpoint": "yemek",
            "is_public": True,
        },
    )
    module.permitted_organizations.add(*Organization.objects.all())


class Migration(migrations.Migration):

    dependencies = [
        ("meals", "0001_initial"),
        ("core", "0014_emeliyyatlar_hamiya_acig"),
        ("authentication", "0015_twofa_reset_token"),
    ]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
