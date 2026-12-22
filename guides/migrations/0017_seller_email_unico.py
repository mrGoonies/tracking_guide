from collections import defaultdict

import django.db.models.functions.text
from django.db import migrations, models


def normalizar_correos(apps, schema_editor):
    """Minúsculas y NULL en vez de '', y aviso claro si hay repetidos."""
    Seller = apps.get_model('guides', 'Seller')
    por_correo = defaultdict(list)
    for seller in Seller.objects.all():
        email = (seller.email or '').strip().lower() or None
        if email:
            por_correo[email].append(seller.nombre)
        if email != seller.email:
            seller.email = email
            seller.save(update_fields=['email'])

    repetidos = {e: n for e, n in por_correo.items() if len(n) > 1}
    if repetidos:
        detalle = '; '.join(f'{e}: {", ".join(n)}' for e, n in repetidos.items())
        raise RuntimeError(
            'Hay correos repetidos en Vendedores / Asistentes. Corrígelos en el '
            f'admin y vuelve a ejecutar migrate. {detalle}'
        )


class Migration(migrations.Migration):

    dependencies = [
        ('guides', '0016_seller_portal'),
    ]

    operations = [
        migrations.RunPython(normalizar_correos, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name='seller',
            constraint=models.UniqueConstraint(django.db.models.functions.text.Lower('email'), name='seller_email_unico', violation_error_message='Ya existe un vendedor o asistente con ese correo.'),
        ),
    ]
