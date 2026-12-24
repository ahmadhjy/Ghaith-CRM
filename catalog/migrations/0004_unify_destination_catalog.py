from django.db import migrations, models


def copy_legacy_destinations(apps, schema_editor):
    catalog = apps.get_model('catalog', 'Destination').objects.using(schema_editor.connection.alias)
    legacy = apps.get_model('display', 'Destination').objects.using(schema_editor.connection.alias)
    existing = {name.casefold() for name in catalog.values_list('name', flat=True)}
    for name in legacy.order_by('pk').values_list('name', flat=True).iterator():
        name = name.strip()
        if name and name.casefold() not in existing:
            catalog.get_or_create(name=name)
            existing.add(name.casefold())


class Migration(migrations.Migration):
    dependencies = [
        ('catalog', '0003_servicefielddefinition_field_type_default'),
        ('display', '0025_lead_request_notes'),
    ]

    operations = [
        migrations.AlterField(
            model_name='destination',
            name='name',
            field=models.CharField(max_length=200, unique=True),
        ),
        migrations.RunPython(copy_legacy_destinations, migrations.RunPython.noop),
    ]
