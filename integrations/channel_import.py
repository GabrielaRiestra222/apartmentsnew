"""Importa reservas de Airbnb, Booking.com u otros canales al CRM.

El iCal de los canales solo trae fechas ocupadas. Para tener también quién entra,
su contacto y el importe, el CRM acepta un CSV (exportado del canal o hecho a mano)
y crea o actualiza en cada fila:

- el cliente (Client), buscado por email, teléfono o nombre;
- la reserva (Booking) confirmada, marcada en notas con ``[CANAL código]`` para
  reconocerla en importaciones posteriores;
- y retira el bloqueo iCal de esas fechas, que pasa a cubrir la propia reserva.

Cada anuncio del canal se enlaza con un apartamento: por el enlace guardado en la
conexión del canal, por el código interno del anuncio (``SP 29-2°A``) frente a la
dirección, o por el nombre. Lo que no se reconoce se devuelve para elegirlo a mano.
"""
import csv
import io
import re
import unicodedata
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q

from bookings.models import Booking
from clients.models import Client
from property_calendar.models import CalendarBlock
from sources.models import BookingSource

from .models import ChannelConnection

CHANNEL_LABELS = dict(ChannelConnection.CHANNEL_CHOICES)

FIELD_ALIASES = {
    'code': ['codigo de confirmacion', 'confirmation code', 'codigo', 'code', 'numero de reserva',
             'reservation number', 'book number', 'booking number', 'reserva', 'localizador', 'referencia'],
    'name': ['nombre del huesped', 'guest name', 'huesped', 'guest', 'nombre del cliente', 'booker name',
             'nombre del reservante', 'guest names', 'nombre de los huespedes', 'nombre', 'name', 'cliente'],
    'phone': ['contacto', 'telefono', 'phone number', 'phone', 'contact', 'movil', 'tel'],
    'email': ['email', 'correo', 'correo electronico', 'e mail'],
    'check_in': ['fecha de inicio', 'start date', 'llegada', 'entrada', 'check in', 'arrival', 'fecha de llegada',
                 'fecha de entrada'],
    'check_out': ['fecha de finalizacion', 'fecha de fin', 'end date', 'salida', 'check out', 'departure',
                  'fecha de salida'],
    'nights': ['noches', 'nights', 'of nights', 'numero de noches'],
    'listing': ['anuncio', 'listing', 'alojamiento', 'tipo de unidad', 'unit type', 'property name',
                'apartamento', 'propiedad', 'property'],
    'guests': ['huespedes', 'personas', 'persons', 'people', 'of adults', 'adultos', 'guests', 'numero de huespedes'],
    'amount': ['ganancias', 'earnings', 'total', 'importe', 'precio', 'price', 'pago', 'payout', 'ingresos'],
    'status': ['estado', 'status'],
}

CANCELLED_WORDS = ('cancel', 'anulad', 'no show', 'no presentado')

MONTHS = {
    'ene': 1, 'jan': 1, 'feb': 2, 'mar': 3, 'abr': 4, 'apr': 4, 'may': 5, 'jun': 6, 'jul': 7,
    'ago': 8, 'aug': 8, 'sep': 9, 'set': 9, 'oct': 10, 'nov': 11, 'dic': 12, 'dec': 12,
}

STREETS = {
    'SP': 'SAN PABLO', 'SANPABLO': 'SAN PABLO', 'SAN PABLO': 'SAN PABLO',
    'RM': 'RUA MAYOR', 'RUA': 'RUA MAYOR', 'RUA MAYOR': 'RUA MAYOR', 'RUAMAYOR': 'RUA MAYOR',
}


def normalize(text):
    text = unicodedata.normalize('NFKD', str(text or '')).encode('ascii', 'ignore').decode()
    return re.sub(r'[^a-z0-9]+', ' ', text.lower()).strip()


def parse_csv(text):
    text = (text or '').lstrip('﻿').strip()
    if not text:
        return []
    try:
        dialect = csv.Sniffer().sniff(text.splitlines()[0], delimiters=',;\t')
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text), dialect)
    rows = [row for row in reader if any(cell.strip() for cell in row)]
    if len(rows) < 2:
        return []
    columns = map_columns(rows[0])
    return [
        {field: (row[index].strip() if index < len(row) else '') for field, index in columns.items()}
        for row in rows[1:]
    ]


def map_columns(header):
    """Devuelve {campo: índice} probando primero coincidencias exactas y luego parciales."""
    normalized = [normalize(cell) for cell in header]
    columns = {}
    for exact in (True, False):
        for field, aliases in FIELD_ALIASES.items():
            if field in columns:
                continue
            for alias in aliases:
                for index, cell in enumerate(normalized):
                    if index in columns.values():
                        continue
                    if (cell == alias) if exact else (alias in cell and len(alias) > 3):
                        columns[field] = index
                        break
                if field in columns:
                    break
    return columns


def parse_date(value, default_year=None):
    value = (value or '').strip()
    if not value:
        return None
    for fmt in ('%Y-%m-%d', '%d/%m/%Y', '%d-%m-%Y', '%d.%m.%Y', '%d/%m/%y', '%Y/%m/%d'):
        try:
            return datetime.strptime(value[:10] if fmt.startswith('%Y') else value, fmt).date()
        except ValueError:
            continue
    # «18 dic 2026», «vie, 18 dic 2026», «18 de diciembre de 2026», «Dec 18, 2026»
    text = normalize(value)
    day = re.search(r'\b(\d{1,2})\b', text)
    year = re.search(r'\b(20\d{2})\b', text)
    month = next((number for word, number in MONTHS.items() if re.search(rf'\b{word}', text)), None)
    if day and month:
        try:
            return date(int(year.group(1)) if year else (default_year or date.today().year), month, int(day.group(1)))
        except ValueError:
            return None
    return None


def parse_amount(value):
    text = re.sub(r'[^\d,.\-]', '', value or '')
    if not text:
        return Decimal('0')
    if ',' in text and '.' in text:
        text = text.replace('.', '').replace(',', '.') if text.rfind(',') > text.rfind('.') else text.replace(',', '')
    elif ',' in text:
        text = text.replace(',', '.') if len(text.split(',')[-1]) <= 2 else text.replace(',', '')
    try:
        return Decimal(text).quantize(Decimal('0.01'))
    except InvalidOperation:
        return Decimal('0')


def parse_int(value, default=1):
    match = re.search(r'\d+', value or '')
    return max(1, int(match.group())) if match else default


def listing_key(listing):
    return normalize(listing)


def address_signature(text):
    """«SP 29-2°A», «San Pablo 29 2ºA» o «Calle San Pablo, 29, 2 A» → ('SAN PABLO', '29', '2A')."""
    plain = unicodedata.normalize('NFKD', str(text or '')).encode('ascii', 'ignore').decode().upper()
    plain = plain.replace('CALLE', ' ').replace('C/', ' ')
    plain = re.sub(r'ATICO\s*/\s*(\d+)', r'\1', plain)  # «atico/4» es la 4ª planta
    match = re.search(
        r'\b(SAN\s*PABLO|SP|RUA\s*MAYOR|RUA|RM)(?=[\s,.\-]*\d)[\s,.\-]*(\d+)[\s,.\-]*'
        r'(\d+)?\s*[Oº°]?\s*[\s,.\-]*(INTERIOR|INT|ATICO|BAJO|[A-Z])?\b',
        plain,
    )
    if not match:
        return None
    street = STREETS.get(re.sub(r'\s+', ' ', match.group(1)).strip()) or STREETS.get(match.group(1).replace(' ', ''))
    floor = match.group(3) or ''
    door = (match.group(4) or '').replace('INT', 'INTERIOR').replace('INTERIORERIOR', 'INTERIOR')
    return street, match.group(2), f'{floor}{door}'


class PropertyMatcher:
    def __init__(self, properties, channel, mapping=None):
        self.properties = list(properties)
        self.by_id = {prop.id: prop for prop in self.properties}
        self.channel = channel
        self.mapping = {listing_key(key): value for key, value in (mapping or {}).items() if value}
        self.saved = {
            listing_key(conn.external_listing_id): conn.property_id
            for conn in ChannelConnection.objects.filter(channel=channel, property__in=self.properties)
            if conn.external_listing_id and not conn.external_listing_id.lower().startswith(f'{channel.lower()}-')
        }
        self.signatures = {}
        for prop in self.properties:
            signature = address_signature(prop.address) or address_signature(prop.title)
            if signature:
                self.signatures.setdefault(signature, []).append(prop)

    def match(self, listing, explicit_id=None):
        key = listing_key(listing)
        for candidate in (explicit_id, self.mapping.get(key), self.saved.get(key)):
            try:
                prop = self.by_id.get(int(candidate)) if candidate else None
            except (TypeError, ValueError):
                prop = None
            if prop:
                return prop, key in self.mapping
        signature = address_signature(listing)
        if signature and len(self.signatures.get(signature, [])) == 1:
            return self.signatures[signature][0], False
        exact = [prop for prop in self.properties if key and normalize(prop.title) in key]
        if len(exact) == 1:
            return exact[0], False
        return None, False


def find_or_create_client(organization, name, email, phone):
    clients = Client.objects.filter(organization=organization)
    client = None
    if email:
        client = clients.filter(email__iexact=email).first()
    digits = re.sub(r'\D', '', phone or '')
    if not client and len(digits) >= 7:
        client = next((c for c in clients.exclude(phone='') if re.sub(r'\D', '', c.phone).endswith(digits[-9:])), None)
    first, _, last = (name or 'Huésped').strip().partition(' ')
    if not client and name:
        client = clients.filter(first_name__iexact=first, last_name__iexact=last).first()
    if client:
        changed = False
        if email and not client.email:
            client.email, changed = email, True
        if phone and not client.phone:
            client.phone, changed = phone[:20], True
        if changed:
            client.save(update_fields=['email', 'phone'])
        return client
    return Client.objects.create(
        organization=organization, first_name=first[:150], last_name=last[:150],
        email=email or '', phone=(phone or '')[:20],
    )


def marker(channel, code):
    return f'[{channel} {code}]'


def ical_note(connection_id, label=''):
    """Nota de un bloqueo importado por iCal: `iCal:<conexión>` y, si se sabe, qué es."""
    return f'iCal:{connection_id} · {label}' if label else f'iCal:{connection_id}'


def ical_notes_q(connection_ids):
    """Filtro de los bloqueos iCal de esas conexiones, con o sin etiqueta.

    Se compara con «iCal:<id>» exacto o seguido de « · » para que iCal:1 no
    arrastre los de iCal:12.
    """
    query = Q(pk__in=[])
    for pk in connection_ids:
        query |= Q(notes=f'iCal:{pk}') | Q(notes__startswith=f'iCal:{pk} · ')
    return query


def release_ical_blocks(property_obj, channel, check_in, check_out):
    """Quita los bloqueos iCal del canal que pisan la reserva: ahora la cubre la reserva."""
    connection_ids = property_obj.channel_connections.filter(channel=channel).values_list('id', flat=True)
    CalendarBlock.objects.filter(
        ical_notes_q(connection_ids),
        property=property_obj, booking__isnull=True,
        start_date__lt=check_out, end_date__gte=check_in,
    ).delete()


def import_reservations(properties, channel, rows, mapping=None, dry_run=False):
    channel = (channel or '').upper()
    if channel not in CHANNEL_LABELS:
        raise ValueError('Canal no válido.')
    matcher = PropertyMatcher(properties, channel, mapping)
    results, unmatched = [], {}
    summary = {'created': 0, 'updated': 0, 'cancelled': 0, 'skipped': 0, 'unmatched': 0, 'errors': 0}

    with transaction.atomic():
        source, _ = BookingSource.objects.get_or_create(
            name=CHANNEL_LABELS[channel], defaults={'source_type': 'PORTAL'},
        )
        for number, row in enumerate(rows, start=1):
            outcome = import_row(row, channel, matcher, source)
            outcome['row'] = number
            results.append(outcome)
            summary[outcome['result']] += 1
            if outcome['result'] == 'unmatched':
                unmatched.setdefault(outcome['listing'], 0)
                unmatched[outcome['listing']] += 1

        # Los anuncios enlazados a mano se recuerdan para la próxima importación.
        for key, property_id in matcher.mapping.items():
            prop = matcher.by_id.get(int(property_id))
            original = next((r['listing'] for r in results if listing_key(r.get('listing')) == key), None)
            if not prop or not original:
                continue
            connection = ChannelConnection.objects.filter(property=prop, channel=channel).first()
            if connection is None:
                ChannelConnection.objects.create(property=prop, channel=channel, external_listing_id=original[:255])
            elif connection.external_listing_id != original:
                connection.external_listing_id = original[:255]
                connection.save(update_fields=['external_listing_id'])

        if dry_run:
            transaction.set_rollback(True)

    return {
        'dry_run': dry_run,
        'summary': summary,
        'unmatched_listings': [{'listing': name, 'rows': count} for name, count in unmatched.items()],
        'results': results,
    }


def import_row(row, channel, matcher, source):
    code = (row.get('code') or '').strip()
    name = (row.get('name') or '').strip()
    listing = (row.get('listing') or '').strip()
    base = {'code': code, 'name': name, 'listing': listing}

    check_in = parse_date(row.get('check_in'))
    check_out = parse_date(row.get('check_out'), default_year=check_in.year if check_in else None)
    if check_in and check_out and check_out <= check_in and not re.search(r'20\d{2}', row.get('check_out') or ''):
        check_out = check_out.replace(year=check_out.year + 1)
    if check_in and not check_out and row.get('nights'):
        check_out = check_in + timedelta(days=parse_int(row['nights']))
    if not check_in or not check_out or check_out <= check_in:
        return {**base, 'result': 'errors', 'message': 'Fechas no válidas.'}
    base.update(check_in=check_in.isoformat(), check_out=check_out.isoformat())

    prop, _ = matcher.match(listing, row.get('property_id'))
    if prop is None:
        return {**base, 'result': 'unmatched', 'message': 'Elige a qué apartamento corresponde este anuncio.'}
    base.update(property_id=prop.id, property=prop.title)

    existing = None
    if code:
        existing = Booking.objects.filter(apartment__in=matcher.properties, notes__contains=marker(channel, code)).first()
    if existing is None:
        # Sin código coincidente, se reconoce una reserva del canal aún sin código con las mismas fechas.
        same_dates = Booking.objects.filter(
            apartment=prop, check_in=check_in, check_out=check_out, source=source,
        ).exclude(status='CANCELLED')
        if code:
            same_dates = same_dates.exclude(notes__contains=f'[{channel} ')
        existing = same_dates.first()

    status_text = normalize(row.get('status'))
    if any(word in status_text for word in CANCELLED_WORDS):
        if existing and existing.status != 'CANCELLED':
            existing.status = 'CANCELLED'
            existing.save()
            return {**base, 'result': 'cancelled', 'booking_id': existing.id, 'message': 'Reserva cancelada en el canal.'}
        return {**base, 'result': 'skipped', 'message': 'Cancelada en el canal; no se importa.'}

    email = (row.get('email') or '').strip()
    phone = (row.get('phone') or '').strip()
    booking = existing or Booking(apartment=prop, source=source)
    if existing and existing.apartment_id != prop.id:
        booking.apartment = prop
    client = find_or_create_client(prop.organization, name, email, phone)
    booking.client = client
    booking.client_name = name[:255] or str(client)
    booking.client_email = email or booking.client_email
    booking.client_phone = (phone or booking.client_phone)[:20]
    booking.check_in, booking.check_out = check_in, check_out
    booking.num_guests = parse_int(row.get('guests'), booking.num_guests or 1)
    amount = parse_amount(row.get('amount'))
    booking.total_price = amount if amount or not existing else booking.total_price
    booking.status = 'CONFIRMED'
    booking.source = source
    tag = marker(channel, code) if code else ''
    if tag and tag not in (booking.notes or ''):
        booking.notes = f'{tag} {booking.notes}'.strip()

    try:
        with transaction.atomic():
            release_ical_blocks(prop, channel, check_in, check_out)
            booking.full_clean(exclude=['client', 'source', 'agency', 'notes'])
            booking.save()
    except ValidationError as error:
        messages = [m for values in getattr(error, 'message_dict', {'': error.messages}).values() for m in values]
        return {**base, 'result': 'errors', 'message': ' '.join(messages) or 'No se pudo guardar.'}
    return {
        **base, 'result': 'updated' if existing else 'created', 'booking_id': booking.id,
        'client_id': client.id, 'message': 'Actualizada.' if existing else 'Creada.',
    }
