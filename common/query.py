from datetime import date

from rest_framework.exceptions import ValidationError


def first_param(request, *names):
    for name in names:
        value = request.query_params.get(name)
        if value:
            return name, value
    return None, None


def int_param(request, *names):
    """Entero de la query string, o None. Un valor inválido responde 400 en vez de 500."""
    name, value = first_param(request, *names)
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        raise ValidationError({name: 'Debe ser un número entero.'})


def date_param(request, *names):
    name, value = first_param(request, *names)
    if value is None:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        raise ValidationError({name: 'Fecha inválida, usa AAAA-MM-DD.'})
