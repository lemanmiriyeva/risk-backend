from django.db import migrations


def forwards(apps, schema_editor):
    """Əməliyyatlar modulu hamıya açıq olur: hər kəs yalnız ÖZ əməliyyatlarını görür
    (məhdudiyyət OperationViewSet.get_queryset-dədir)."""
    Module = apps.get_model("core", "Module")
    Module.objects.filter(code="operations").update(is_public=True)
    # "Müraciətlər" modulunun yeni adı
    Module.objects.filter(code="tickets").update(title="Texniki dəstək sistemi")


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0013_hamiya_acig_moduller"),
    ]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
