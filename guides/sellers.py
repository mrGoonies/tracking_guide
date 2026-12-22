"""Vendedores y asistentes: visibilidad de guías, ingreso y cruce con el ERP."""

import secrets
import threading
import uuid
from collections import defaultdict
from datetime import timedelta

from django.contrib.auth.models import Group, User
from django.db import transaction
from django.db.models import Count
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from .models import DispatchGuide, Seller, SellerAlias, SellerLoginCode
from .services import send_seller_login_code
from .utils import normalize_name

DOMINIO_CORPORATIVO = 'irritec.com'
DURACION_SESION = timedelta(days=30)
MINUTOS_CODIGO = 10
MAX_INTENTOS = 5
MAX_CODIGOS_HORA = 5
MAX_CODIGOS_DIA = 10
# Holgado: toda una oficina suele salir a internet con la misma IP.
MAX_CODIGOS_IP_HORA = 60


# ── Visibilidad ──────────────────────────────────────────────────────────────

def visible_issuers(seller):
    """
    Sellers cuyas guías puede ver ``seller``: él mismo y, según su tipo, sus
    vendedores asociados o sus asistentes. No se encadena: dos vendedores que
    comparten asistente no ven las guías propias del otro.
    """
    if seller.tipo == Seller.TIPO_ASISTENTE:
        relacionados = seller.vendedores_asociados.filter(tipo=Seller.TIPO_VENDEDOR)
    else:
        relacionados = seller.asistentes.filter(tipo=Seller.TIPO_ASISTENTE)
    ids = {seller.pk, *relacionados.values_list('pk', flat=True)}
    return Seller.objects.filter(pk__in=ids)


def visible_guides(seller):
    """Única regla de acceso del portal; la usan el listado y el detalle."""
    return DispatchGuide.objects.filter(vendedor__in=visible_issuers(seller))


# ── Cruce de nombres con el ERP ──────────────────────────────────────────────

class SellerIndex:
    """
    Cruza el "Creado por" del ERP con un Seller activo. En orden: alias, nombre
    completo y, por último, usuario del correo (ventas4@ → "ventas4.") o nombre
    parcial por palabras completas ("Benjamin" → "Benjamín Rojas").

    Si calza con más de una persona no se elige ninguna: en el portal, una
    asociación equivocada muestra las guías a otro. Por eso también se
    consideran los inactivos, que pueden generar ambigüedad.
    """

    def __init__(self):
        self.sellers = list(Seller.objects.only('id', 'nombre', 'email', 'activo'))
        por_id = {s.pk: s for s in self.sellers}
        self.alias = {
            clave: por_id[seller_id]
            for clave, seller_id in SellerAlias.objects.values_list('clave', 'seller_id')
            if seller_id in por_id
        }
        self.por_nombre = defaultdict(list)
        self.por_usuario = defaultdict(list)
        for seller in self.sellers:
            self.por_nombre[normalize_name(seller.nombre)].append(seller)
            if seller.email:
                usuario = normalize_name(seller.email.partition('@')[0])
                self.por_usuario[usuario].append(seller)

    def _por_palabras(self, clave):
        buscadas = set(clave.split())
        encontrados = []
        for seller in self.sellers:
            palabras = set(normalize_name(seller.nombre).split())
            # Al revés (el ERP trae más palabras) se piden al menos dos en
            # común: "Ana Soto" no es necesariamente la persona "Ana".
            if buscadas <= palabras or (len(palabras) > 1 and palabras <= buscadas):
                encontrados.append(seller)
        return encontrados

    def match(self, name):
        clave = normalize_name(name)
        if not clave:
            return None
        if clave in self.alias:
            candidatos = [self.alias[clave]]
        else:
            # Usuario y nombre parcial pesan igual: "ana" puede ser ana@ o
            # el nombre de otra Ana.
            candidatos = self.por_nombre.get(clave) or list(
                {*self.por_usuario.get(clave, ()), *self._por_palabras(clave)}
            )
        if len(candidatos) == 1 and candidatos[0].activo:
            return candidatos[0]
        return None


def unlinked_names():
    """Nombres del ERP en guías sin vendedor asociado: [(nombre, total)]."""
    return list(
        DispatchGuide.objects.filter(vendedor__isnull=True, vendedor_nombre__gt='')
        .order_by()
        .values_list('vendedor_nombre')
        .annotate(total=Count('id'))
        .order_by('-total', 'vendedor_nombre')
    )


def link_guides(nombre, seller):
    """Asocia a ``seller`` las guías sin vendedor importadas con ese nombre."""
    return DispatchGuide.objects.filter(
        vendedor__isnull=True, vendedor_nombre=nombre
    ).update(vendedor=seller, vendedor_nombre=None)


@transaction.atomic
def assign_erp_name(nombre, seller):
    """Recuerda el nombre como alias y corrige las guías ya importadas."""
    clave = normalize_name(nombre)
    if clave:
        SellerAlias.objects.update_or_create(
            clave=clave, defaults={'nombre': nombre, 'seller': seller}
        )
    return link_guides(nombre, seller)


# ── Ingreso con código ───────────────────────────────────────────────────────

def is_corporate_email(email):
    return email.rpartition('@')[2].lower() == DOMINIO_CORPORATIVO


def _hash_code(token, codigo):
    # HMAC con SECRET_KEY: un hash simple de 6 dígitos se revierte al instante.
    return salted_hmac(
        'guides.seller-login', f'{token}:{codigo}', algorithm='sha256'
    ).hexdigest()


def _has_other_role(user):
    return (
        user.is_staff
        or user.is_superuser
        or user.groups.filter(name__in=['Coordinador', 'Transportista']).exists()
    )


def _can_sign_in(seller):
    if not seller.activo or not seller.email or not is_corporate_email(seller.email):
        return False
    return seller.user is None or (
        seller.user.is_active and not _has_other_role(seller.user)
    )


def _send_in_background(*args):
    # En segundo plano para que la respuesta tarde lo mismo exista o no el
    # correo. El hilo no usa la base de datos.
    threading.Thread(target=send_seller_login_code, args=args).start()


def request_login_code(email, ip=None):
    """
    Envía un código si el correo corresponde a un Seller habilitado.

    Siempre devuelve un token, también si no se envió nada, para que quien
    llama no pueda revelar qué correos están registrados.
    """
    ahora = timezone.now()
    SellerLoginCode.objects.filter(creado__lt=ahora - timedelta(days=2)).delete()

    token = uuid.uuid4()
    seller = Seller.objects.select_related('user').filter(email=email.lower()).first()
    if seller is None or not _can_sign_in(seller):
        return token

    hace_una_hora = ahora - timedelta(hours=1)
    propios = SellerLoginCode.objects.filter(seller=seller)
    if (
        propios.filter(creado__gte=hace_una_hora).count() >= MAX_CODIGOS_HORA
        or propios.filter(creado__gte=ahora - timedelta(days=1)).count() >= MAX_CODIGOS_DIA
        or (ip and SellerLoginCode.objects.filter(
            ip=ip, creado__gte=hace_una_hora
        ).count() >= MAX_CODIGOS_IP_HORA)
    ):
        return token

    codigo = f'{secrets.randbelow(10**6):06d}'
    SellerLoginCode.objects.create(
        token=token,
        seller=seller,
        email=seller.email,
        codigo_hash=_hash_code(token, codigo),
        ip=ip,
        vence=ahora + timedelta(minutes=MINUTOS_CODIGO),
    )
    _send_in_background(seller.email, seller.nombre, codigo, MINUTOS_CODIGO)
    return token


def _ensure_user(seller):
    if seller.user is None:
        username = f'vendedor-{seller.pk}'
        # Nunca se toma una cuenta existente, aunque coincida el nombre.
        if User.objects.filter(username=username).exists():
            username = f'{username}-{uuid.uuid4().hex[:8]}'
        seller.user = User.objects.create_user(
            username, email=seller.email, first_name=seller.nombre[:150]
        )
        seller.save(update_fields=['user'])
    group, _ = Group.objects.get_or_create(name='Vendedor')
    seller.user.groups.add(group)
    return seller.user


@transaction.atomic
def verify_login_code(token, codigo):
    """Devuelve el Seller (con su usuario listo) o None si no es válido."""
    intento = (
        SellerLoginCode.objects.select_for_update()
        .filter(
            token=token,
            usado__isnull=True,
            vence__gt=timezone.now(),
            intentos__lt=MAX_INTENTOS,
        )
        .first()
    )
    if intento is None:
        return None

    intento.intentos += 1
    if not constant_time_compare(intento.codigo_hash, _hash_code(token, codigo)):
        intento.save(update_fields=['intentos'])
        return None

    intento.usado = timezone.now()
    intento.save(update_fields=['intentos', 'usado'])

    seller = Seller.objects.select_for_update().get(pk=intento.seller_id)
    if seller.email != intento.email or not _can_sign_in(seller):
        return None
    _ensure_user(seller)
    return seller
