from django.db import migrations


def forwards(apps, schema_editor):
    """Risk modulunun «RCSA» alt-modulu yaradılır və bütün qurumlara bağlanır ki, qurum adminləri
    «Modul icazələri» səhifəsində validatorları (alt-modul adminlərini) təyin edə bilsin."""
    Module = apps.get_model("core", "Module")
    SubModule = apps.get_model("core", "SubModule")
    Organization = apps.get_model("authentication", "Organization")
    risk = Module.objects.filter(code="risk").first()
    if not risk:       # təzə bazada risk modulunu `seed_modules` yaradır (RCSA alt-modulunu da)
        return
    sub, _ = SubModule.objects.get_or_create(
        module=risk, code="rcsa", defaults={"title": "RCSA", "url_endpoint": "rcsa"},
    )
    sub.permitted_organizations.add(*Organization.objects.all())


class Migration(migrations.Migration):

    dependencies = [
        ("rcsa", "0001_initial"),
        ("core", "0014_emeliyyatlar_hamiya_acig"),
    ]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
