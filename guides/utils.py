def is_admin(user):
    return user.is_staff


def is_coordinador(user):
    return user.groups.filter(name='Coordinador').exists()


def is_transportista(user):
    return user.groups.filter(name='Transportista').exists() and not user.is_staff


def is_vendedor(user):
    """Vendedor o asistente comercial con acceso al portal de solo lectura."""
    return user.groups.filter(name='Vendedor').exists() and not user.is_staff


def get_home_url_for_user(user):
    if is_transportista(user):
        return 'transportista_guides'
    if is_admin(user) or is_coordinador(user):
        return 'hub'
    if is_vendedor(user):
        return 'seller_guides'
    return 'no_access'
