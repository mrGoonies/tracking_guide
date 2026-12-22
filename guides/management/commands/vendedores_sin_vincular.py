from django.core.management.base import BaseCommand
from django.db.models import Count

from guides.models import DispatchGuide
from guides.sellers import build_seller_index, match_seller


class Command(BaseCommand):
    help = (
        'Lista los nombres de vendedor importados del ERP que no están vinculados '
        'a un Vendedor / Asistente: sus guías no aparecen en el portal. Con '
        '--vincular, asocia las que ahora calzan exactamente con un nombre activo.'
    )

    def add_arguments(self, parser):
        parser.add_argument('--vincular', action='store_true')

    def handle(self, *args, **options):
        index = build_seller_index()
        nombres = (
            DispatchGuide.objects.filter(vendedor__isnull=True)
            .exclude(vendedor_nombre__isnull=True)
            .exclude(vendedor_nombre='')
            .order_by()
            .values('vendedor_nombre')
            .annotate(total=Count('id'))
            .order_by('-total', 'vendedor_nombre')
        )
        for fila in list(nombres):
            nombre, total = fila['vendedor_nombre'], fila['total']
            seller = match_seller(nombre, index)
            if seller and options['vincular']:
                DispatchGuide.objects.filter(
                    vendedor__isnull=True, vendedor_nombre=nombre
                ).update(vendedor=seller, vendedor_nombre=None)
                estado = f'vinculadas a {seller.nombre}'
            elif seller:
                estado = f'calza con {seller.nombre} (usa --vincular)'
            else:
                estado = 'sin coincidencia'
            self.stdout.write(f'{nombre}: {total} guía(s), {estado}')

        sin_nombre = DispatchGuide.objects.filter(vendedor__isnull=True).exclude(
            vendedor_nombre__gt=''
        ).count()
        self.stdout.write(f'Guías sin ningún vendedor registrado: {sin_nombre}')
