"""Portal de solo lectura para vendedores y asistentes comerciales."""

import ipaddress
import uuid

from django import forms
from django.contrib.auth import login
from django.core.paginator import Paginator
from django.db.models import Case, CharField, F, IntegerField, OuterRef, Q, Subquery, Value, When
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from .decorators import seller_required
from .models import DispatchGuide, GuideStage, GuideStagePhoto
from .sellers import (
    DOMINIO_CORPORATIVO,
    DURACION_SESION,
    MINUTOS_CODIGO,
    is_corporate_email,
    request_login_code,
    verify_login_code,
    visible_guides,
    visible_issuers,
)
from .utils import get_home_url_for_user

GUIAS_POR_PAGINA = 20
ESTADOS_ACTIVOS = ('emitida', 'asignada', 'en_ruta')
ESTADOS_RESULTADO = ('entregada', 'rechazada')
# Pestañas del listado y los estados visibles de cada una; None = todas.
FILTROS = {
    'activas': ESTADOS_ACTIVOS,
    'entregadas': ('entregada',),
    'rechazadas': ('rechazada',),
    'todas': None,
}


# ── Ingreso ──────────────────────────────────────────────────────────────────

class SellerEmailForm(forms.Form):
    email = forms.EmailField(
        label='Correo corporativo',
        max_length=254,
        error_messages={
            'required': 'Ingresa tu correo.',
            'invalid': 'Ingresa un correo válido.',
        },
        widget=forms.EmailInput(attrs={
            'autocomplete': 'email',
            'autofocus': True,
            'placeholder': f'nombre@{DOMINIO_CORPORATIVO}',
        }),
    )

    def clean_email(self):
        email = self.cleaned_data['email'].strip().lower()
        if not is_corporate_email(email):
            raise forms.ValidationError(f'Usa tu correo @{DOMINIO_CORPORATIVO}.')
        return email


class SellerCodeForm(forms.Form):
    codigo = forms.RegexField(
        label='Código de 6 dígitos',
        regex=r'^[0-9]{6}$',
        error_messages={
            'required': 'Ingresa el código.',
            'invalid': 'El código tiene 6 dígitos.',
        },
        widget=forms.TextInput(attrs={
            'autocomplete': 'one-time-code',
            'inputmode': 'numeric',
            'maxlength': 6,
            'autofocus': True,
        }),
    )


def _client_ip(request):
    # Detrás del proxy REMOTE_ADDR es siempre el proxy. El encabezado se puede
    # falsificar: el límite por IP es un complemento del límite por persona.
    raw = request.META.get('HTTP_X_FORWARDED_FOR', '').split(',')[0].strip()
    try:
        return str(ipaddress.ip_address(raw or request.META.get('REMOTE_ADDR', '')))
    except ValueError:
        return None


@never_cache
@require_http_methods(['GET', 'POST'])
def seller_login(request):
    """Paso 1: pide el correo y envía el código."""
    if request.user.is_authenticated:
        return redirect(get_home_url_for_user(request.user))

    form = SellerEmailForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        email = form.cleaned_data['email']
        token = request_login_code(email, _client_ip(request))
        request.session['seller_login'] = {'token': str(token), 'email': email}
        return redirect('seller_verify')
    return render(request, 'guides/seller_login.html', {'form': form})


@never_cache
@require_http_methods(['GET', 'POST'])
def seller_verify(request):
    """Paso 2: valida el código en el mismo navegador que lo pidió."""
    if request.user.is_authenticated:
        return redirect(get_home_url_for_user(request.user))
    pendiente = request.session.get('seller_login')
    if not pendiente:
        return redirect('seller_login')

    form = SellerCodeForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        seller = verify_login_code(
            uuid.UUID(pendiente['token']), form.cleaned_data['codigo']
        )
        if seller:
            login(request, seller.user, backend='django.contrib.auth.backends.ModelBackend')
            request.session.pop('seller_login', None)
            request.session['seller_email'] = seller.email
            # Fecha fija: 30 días desde el ingreso, no desde la última visita.
            request.session.set_expiry(timezone.now() + DURACION_SESION)
            return redirect('seller_guides')
        form.add_error('codigo', 'Código incorrecto o vencido. Revísalo o pide uno nuevo.')
    return render(request, 'guides/seller_login.html', {
        'form': form,
        'email': pendiente['email'],
        'minutos': MINUTOS_CODIGO,
    })


# ── Portal ───────────────────────────────────────────────────────────────────

def _with_result(guides):
    """
    Agrega ``estado_visible``. Toda guía pasa a 'cerrada' a las 24 horas, lo que
    no le dice nada al vendedor: para esas se informa si se entregó o rechazó.
    """
    resultado = GuideStage.objects.filter(
        guia=OuterRef('pk'), estado__in=ESTADOS_RESULTADO
    ).order_by('-timestamp', '-pk')
    return guides.annotate(
        estado_visible=Case(
            When(estado='cerrada', then=Coalesce(
                Subquery(resultado.values('estado')[:1]), Value('cerrada')
            )),
            default=F('estado'),
            output_field=CharField(),
        ),
        resultado_fecha=Case(
            When(estado__in=ESTADOS_ACTIVOS, then=Value(None)),
            default=Subquery(resultado.values('timestamp')[:1]),
        ),
        resultado_id=Case(
            When(estado__in=ESTADOS_ACTIVOS, then=Value(None)),
            default=Subquery(resultado.values('pk')[:1]),
        ),
        resultado_obs=Case(
            When(estado__in=ESTADOS_ACTIVOS, then=Value(None)),
            default=Subquery(resultado.values('observaciones')[:1]),
        ),
    ).annotate(
        # PDF de esa misma etapa, no de un intento de entrega anterior.
        pdf_firmado=Subquery(
            GuideStagePhoto.objects.filter(
                etapa_id=OuterRef('resultado_id'), pdf_backup__gt=''
            ).order_by('orden', 'pk').values('pdf_backup')[:1]
        ),
    ).select_related('cliente', 'vendedor', 'transportista')


def _label_state(guide):
    guide.estado_visible_label = dict(DispatchGuide.STATUS_CHOICES)[guide.estado_visible]
    return guide


@seller_required
@require_safe
def seller_guides(request):
    emisores = list(visible_issuers(request.seller))
    guides = _with_result(visible_guides(request.seller))

    busqueda = request.GET.get('q', '').strip()
    filtro = request.GET.get('filtro')
    if filtro not in FILTROS:
        filtro = 'activas'
    if busqueda:
        # La búsqueda ignora las pestañas y deja primero la coincidencia exacta.
        guides = guides.filter(
            Q(numero_guia__icontains=busqueda) | Q(nv__icontains=busqueda)
        ).annotate(
            exacta=Case(
                When(Q(numero_guia__iexact=busqueda) | Q(nv__iexact=busqueda), then=0),
                default=1,
                output_field=IntegerField(),
            )
        ).order_by('exacta', 'nv', '-fecha_creacion', '-pk')
        estados = ESTADOS_ACTIVOS + ESTADOS_RESULTADO
    else:
        estados = FILTROS[filtro]
        if estados:
            guides = guides.filter(estado_visible__in=estados)
        else:
            estados = ESTADOS_ACTIVOS + ESTADOS_RESULTADO
        # En entregadas y rechazadas, lo último resuelto primero.
        orden = '-resultado_fecha' if filtro in ('entregadas', 'rechazadas') else '-fecha_creacion'
        guides = guides.order_by(orden, '-pk')

    estado = request.GET.get('estado', '')
    if estado in estados:
        guides = guides.filter(estado_visible=estado)
    else:
        estado = ''

    emisor = request.GET.get('emisor', '')
    if emisor in {str(e.pk) for e in emisores}:
        guides = guides.filter(vendedor_id=emisor)
    else:
        emisor = ''

    page = Paginator(guides, GUIAS_POR_PAGINA).get_page(request.GET.get('page'))
    for guide in page:
        _label_state(guide)

    params = request.GET.copy()
    params.pop('page', None)
    return render(request, 'guides/seller_guides.html', {
        'page': page,
        'filtro': filtro,
        'pestanas': [(f, f.capitalize()) for f in FILTROS],
        'busqueda': busqueda,
        'estado': estado,
        'estado_choices': [c for c in DispatchGuide.STATUS_CHOICES if c[0] in estados],
        'emisor': emisor,
        'emisores': emisores,
        'con_filtros': bool(busqueda or estado or emisor),
        'querystring': params.urlencode(),
    })


@seller_required
@require_safe
def seller_guide_detail(request, guide_id):
    guide = _label_state(get_object_or_404(
        _with_result(visible_guides(request.seller)), pk=guide_id
    ))
    stages = guide.etapas.prefetch_related('fotos').order_by('-timestamp', '-pk')
    return render(request, 'guides/seller_guide_detail.html', {
        'guide': guide,
        'stages': stages,
    })
