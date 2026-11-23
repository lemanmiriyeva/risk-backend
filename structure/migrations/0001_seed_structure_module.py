from django.db import migrations


def forwards(apps, schema_editor):
    """Struktur modulu yaradılır (hamıya açıq) və bütün qurumlara bağlanır ki, qurum adminləri
    "Modul icazələri" səhifəsində modul adminini təyin edə bilsin."""
    Module = apps.get_model("core", "Module")
    Organization = apps.get_model("authentication", "Organization")
    module, _ = Module.objects.get_or_create(
        code="structure",
        defaults={
            "title": "Təşkilati struktur",
            "description": "Şöbələr, əməkdaşlar, vəzifələr və əlaqə məlumatları.",
            "url_endpoint": "struktur",
            "is_public": True,
        },
    )
    module.permitted_organizations.add(*Organization.objects.all())


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0013_hamiya_acig_moduller"),
        ("authentication", "0015_twofa_reset_token"),
    ]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
