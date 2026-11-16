from django.db import migrations


def forwards(apps, schema_editor):
    """Müraciətlər modulu hamıya açıqdır, amma qurum adminlərinin "Modul icazələri" səhifəsində
    görünməsi və modul admini təyin edilə bilməsi üçün modul bütün qurumlara bağlanır."""
    Module = apps.get_model("core", "Module")
    Organization = apps.get_model("authentication", "Organization")
    module = Module.objects.filter(code="tickets").first()
    if module:
        module.permitted_organizations.add(*Organization.objects.all())


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0013_hamiya_acig_moduller"),
        ("authentication", "0014_sobe_struktur_bolme_adlari"),
        ("tickets", "0003_ticket_assignees"),
    ]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
