from functools import wraps
from django.shortcuts import redirect
from django.contrib import messages
from django.contrib.auth import logout
from django.views.decorators.cache import never_cache

from .models import Seller
from .utils import get_home_url_for_user, is_vendedor


def admin_or_coordinador_required(view_func):
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect('login')
        if request.user.is_staff or request.user.groups.filter(name='Coordinador').exists():
            return view_func(request, *args, **kwargs)
        messages.error(request, 'No tienes permisos para acceder a esta sección.')
        return redirect(get_home_url_for_user(request.user))
    return wrapper


def admin_required(view_func):
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect('login')
        if request.user.is_staff:
            return view_func(request, *args, **kwargs)
        messages.error(request, 'Solo administradores pueden acceder a esta sección.')
        return redirect(get_home_url_for_user(request.user))
    return wrapper


def seller_required(view_func):
    """
    Exige un vendedor/asistente activo y lo deja en ``request.seller``.

    Se revisa en cada petición: desactivar el Seller o cambiar su correo corta
    las sesiones ya abiertas, que duran hasta 30 días.
    """
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect('seller_login')
        if not is_vendedor(request.user):
            messages.error(request, 'No tienes permisos para acceder a esta sección.')
            return redirect(get_home_url_for_user(request.user))
        seller = Seller.objects.filter(user=request.user, activo=True).first()
        if (
            seller is None
            or not seller.email
            or request.session.get('seller_email') != seller.email
        ):
            logout(request)
            messages.error(request, 'Tu sesión ya no es válida. Ingresa nuevamente.')
            return redirect('seller_login')
        request.seller = seller
        return view_func(request, *args, **kwargs)
    return never_cache(wrapper)
