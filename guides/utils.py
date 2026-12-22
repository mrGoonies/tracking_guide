import unicodedata


def normalize_name(value):
    """Sin tildes, mayúsculas, puntuación ni espacios repetidos: 'Ventas4.' → 'ventas4'."""
    nfkd = unicodedata.normalize('NFKD', str(value or ''))
    sin_tildes = ''.join(c for c in nfkd if not unicodedata.combining(c))
    limpio = ''.join(c if c.isalnum() else ' ' for c in sin_tildes.casefold())
    return ' '.join(limpio.split())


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
