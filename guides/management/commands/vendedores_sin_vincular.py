from django.core.management.base import BaseCommand

from guides.models import DispatchGuide
from guides.sellers import SellerIndex, link_guides, unlinked_names


class Command(BaseCommand):
    help = (
        'Lista los nombres de vendedor importados del ERP que no están vinculados '
        'a un Vendedor / Asistente: sus guías no aparecen en el portal. Con '
        '--vincular, asocia las que ahora calzan con una persona activa.'
    )

    def add_arguments(self, parser):
        parser.add_argument('--vincular', action='store_true')

    def handle(self, *args, **options):
        index = SellerIndex()
        for nombre, total in unlinked_names():
            seller = index.match(nombre)
            if seller and options['vincular']:
                link_guides(nombre, seller)
                estado = f'vinculadas a {seller.nombre}'
            elif seller:
                estado = f'calza con {seller.nombre} (usa --vincular)'
            else:
                estado = 'sin coincidencia (asígnalo en la pantalla Vincular vendedores)'
            self.stdout.write(f'{nombre}: {total} guía(s), {estado}')

        sin_nombre = DispatchGuide.objects.filter(vendedor__isnull=True).exclude(
            vendedor_nombre__gt=''
        ).count()
        self.stdout.write(f'Guías sin ningún vendedor registrado: {sin_nombre}')
