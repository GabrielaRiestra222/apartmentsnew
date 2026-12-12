"""Precio de una estancia según las tarifas de temporada del apartamento.

Las tarifas del CRM se guardan en ``Property.equipment``:
  - ``price_15_days``: importe total de 15 noches.
  - ``price_1_month``, ``price_2_months``, ``price_3_5_months``, ``price_6_months``:
    precio mensual para estancias de esa duración.

Cada tramo se prorratea por noches (un mes = 30 noches). Si un tramo no tiene
precio se usa el inmediatamente inferior, y al final la tarifa por noche.
"""
from decimal import ROUND_HALF_UP, Decimal

from .serializers import first_equipment_value

CENT = Decimal('0.01')
NIGHTS_PER_MONTH = Decimal('30')

# (noches mínimas, clave, noches que cubre el importe, etiqueta)
STAY_TIERS = (
    (180, 'price_6_months', NIGHTS_PER_MONTH, 'Tarifa 6 meses o más'),
    (90, 'price_3_5_months', NIGHTS_PER_MONTH, 'Tarifa 3 a 5 meses'),
    (60, 'price_2_months', NIGHTS_PER_MONTH, 'Tarifa 2 meses'),
    (30, 'price_1_month', NIGHTS_PER_MONTH, 'Tarifa mensual'),
    (15, 'price_15_days', Decimal('15'), 'Tarifa 15 días'),
)


def _decimal(value):
    try:
        number = Decimal(str(value).replace(',', '.'))
    except (ArithmeticError, ValueError, TypeError):
        return None
    return number if number.is_finite() and number > 0 else None


def nightly_rate(property_obj, nights):
    """Devuelve (precio por noche, etiqueta del tramo aplicado)."""
    for min_nights, key, covered_nights, label in STAY_TIERS:
        if nights < min_nights:
            continue
        amount = _decimal(first_equipment_value(property_obj.equipment, key, ''))
        if amount:
            return amount / covered_nights, label
    return Decimal(property_obj.price_per_night), 'Tarifa por noche'


def stay_quote(property_obj, check_in, check_out, deposit_percent=Decimal('30')):
    nights = (check_out - check_in).days
    rate, label = nightly_rate(property_obj, nights)
    lodging = (rate * nights).quantize(CENT, rounding=ROUND_HALF_UP)
    cleaning = Decimal(property_obj.cleaning_fee or 0).quantize(CENT)
    total = lodging + cleaning
    return {
        'nights': nights,
        'tier': label,
        'nightly_rate': rate.quantize(CENT, rounding=ROUND_HALF_UP),
        'lodging': lodging,
        'cleaning_fee': cleaning,
        'total': total,
        'deposit_percent': deposit_percent,
        'deposit': (total * deposit_percent / Decimal('100')).quantize(CENT, rounding=ROUND_HALF_UP),
    }
