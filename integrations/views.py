import hmac
import json
import re
from datetime import timedelta
from urllib.request import Request
from urllib.error import URLError, HTTPError
from django.conf import settings
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status, viewsets
from rest_framework.decorators import action, api_view, authentication_classes, permission_classes, throttle_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

import logging

from common.netutil import open_public_url
from common.throttles import ContactRateThrottle, PublicBookingRateThrottle, PublicQuoteRateThrottle
from common.permissions import IsStaffRole, OwnerScopedQuerysetMixin, sees_all_organizations
from property_calendar.models import CalendarBlock
from properties.models import Property
from .channel_import import ical_note, ical_notes_q, import_reservations, parse_csv
from .stripe_checkout import create_deposit_checkout, stripe_enabled
from .models import (
    AutomationEvent,
    AutomationWebhook,
    ChannelConnection,
    DynamicPricingRule,
    GuestCheckIn,
    InboxMessage,
    PaymentIntent,
    SeasonalRate,
    SmartLockCode,
)
from .serializers import (
    AutomationEventSerializer,
    AutomationWebhookSerializer,
    ChannelConnectionSerializer,
    ContactRequestSerializer,
    PublicQuoteSerializer,
    DynamicPricingRuleSerializer,
    GuestCheckInSerializer,
    InboxMessageSerializer,
    PaymentIntentSerializer,
    PublicBookingSerializer,
    SeasonalRateSerializer,
    SmartLockCodeSerializer,
)


logger = logging.getLogger(__name__)


class ChannelConnectionViewSet(OwnerScopedQuerysetMixin, viewsets.ModelViewSet):
    queryset = ChannelConnection.objects.select_related('property').order_by('property__title', 'channel')
    serializer_class = ChannelConnectionSerializer
    permission_classes = [IsStaffRole]
    organization_lookup = 'property__organization'
    organization_check = 'property.organization_id'

    @action(detail=True, methods=['post'], url_path='sync-ical')
    def sync_ical(self, request, pk=None):
        connection = self.get_object()
        if not connection.ical_import_url:
            return Response({'detail': 'No iCal import URL configured.'}, status=status.HTTP_400_BAD_REQUEST)

        ok, result = sync_connection(connection)
        if not ok:
            return Response({'detail': result}, status=status.HTTP_502_BAD_GATEWAY)
        return Response({'imported': result})

    @action(detail=False, methods=['post'], url_path='import-reservations')
    def import_reservations(self, request):
        """Importa un CSV de reservas del canal: huésped, contacto, fechas e importe."""
        data = request.data
        rows = data.get('rows')
        if not isinstance(rows, list):
            rows = parse_csv(data.get('csv') or '')
        if not rows:
            return Response({'detail': 'El archivo no tiene filas o no se reconocen las columnas.'},
                            status=status.HTTP_400_BAD_REQUEST)
        if len(rows) > 2000:
            return Response({'detail': 'Máximo 2000 filas por importación.'}, status=status.HTTP_400_BAD_REQUEST)
        mapping = data.get('mapping') if isinstance(data.get('mapping'), dict) else {}
        try:
            result = import_reservations(
                scoped_properties(request.user), data.get('channel'), rows, mapping,
                dry_run=str(data.get('dry_run', '')).lower() in ('1', 'true', 'yes'),
            )
        except ValueError as error:
            return Response({'detail': str(error)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(result)


def scoped_properties(user):
    properties = Property.objects.select_related('organization')
    if sees_all_organizations(user):
        return properties
    return properties.filter(organization_id=user.organization_id)


class SeasonalRateViewSet(OwnerScopedQuerysetMixin, viewsets.ModelViewSet):
    queryset = SeasonalRate.objects.select_related('property').order_by('start_date')
    serializer_class = SeasonalRateSerializer
    permission_classes = [IsStaffRole]
    organization_lookup = 'property__organization'
    organization_check = 'property.organization_id'


class InboxMessageViewSet(OwnerScopedQuerysetMixin, viewsets.ModelViewSet):
    queryset = InboxMessage.objects.select_related('booking', 'booking__apartment', 'client').order_by('-created_at')
    serializer_class = InboxMessageSerializer
    permission_classes = [IsStaffRole]
    organization_lookup = 'organization'
    assign_organization = True


class GuestCheckInViewSet(OwnerScopedQuerysetMixin, viewsets.ModelViewSet):
    queryset = GuestCheckIn.objects.select_related('booking').order_by('-created_at')
    serializer_class = GuestCheckInSerializer
    permission_classes = [IsStaffRole]
    organization_lookup = 'booking__apartment__organization'
    organization_check = 'booking.apartment.organization_id'


class SmartLockCodeViewSet(OwnerScopedQuerysetMixin, viewsets.ModelViewSet):
    queryset = SmartLockCode.objects.select_related('property', 'booking').order_by('-created_at')
    serializer_class = SmartLockCodeSerializer
    permission_classes = [IsStaffRole]
    organization_lookup = 'property__organization'
    organization_check = 'property.organization_id'


class DynamicPricingRuleViewSet(OwnerScopedQuerysetMixin, viewsets.ModelViewSet):
    queryset = DynamicPricingRule.objects.select_related('property').order_by('property__title', 'name')
    serializer_class = DynamicPricingRuleSerializer
    permission_classes = [IsStaffRole]
    organization_lookup = 'property__organization'
    organization_check = 'property.organization_id'


class PaymentIntentViewSet(OwnerScopedQuerysetMixin, viewsets.ModelViewSet):
    queryset = PaymentIntent.objects.select_related('booking').order_by('-created_at')
    serializer_class = PaymentIntentSerializer
    permission_classes = [IsStaffRole]
    organization_lookup = 'booking__apartment__organization'
    organization_check = 'booking.apartment.organization_id'

    def perform_create(self, serializer):
        self._check_organization(serializer)
        intent = serializer.save()
        if not intent.checkout_url:
            intent.checkout_url = f'{settings.CRM_BASE_URL}/payments?booking={intent.booking_id}&amount={intent.amount}'
            intent.save(update_fields=['checkout_url'])


class AutomationWebhookViewSet(viewsets.ModelViewSet):
    queryset = AutomationWebhook.objects.order_by('event', 'name')
    serializer_class = AutomationWebhookSerializer
    permission_classes = [IsStaffRole]

    @action(detail=True, methods=['post'], url_path='test')
    def test(self, request, pk=None):
        webhook = self.get_object()
        event = dispatch_webhook(webhook, {'test': True, 'source': 'dashboard'})
        return Response(AutomationEventSerializer(event).data)


class AutomationEventViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = AutomationEvent.objects.select_related('webhook').order_by('-created_at')
    serializer_class = AutomationEventSerializer
    permission_classes = [IsStaffRole]


@api_view(['POST'])
@permission_classes([AllowAny])
@throttle_classes([PublicBookingRateThrottle])
def public_booking(request):
    serializer = PublicBookingSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    booking = serializer.save()
    trigger_automation('BOOKING_CREATED', {
        'booking_id': booking.id,
        'property': booking.apartment.title,
        'guest_name': booking.client_name,
        'guest_email': booking.client_email,
        'check_in': str(booking.check_in),
        'check_out': str(booking.check_out),
        'total_price': str(booking.total_price),
    })
    data = serializer.to_representation(booking)
    data['checkout_url'] = ''
    if stripe_enabled():
        try:
            data['checkout_url'] = create_deposit_checkout(booking)
        except Exception:  # Stripe caído o mal configurado: la reserva queda registrada igualmente.
            logger.exception('No se pudo crear el Checkout de Stripe para la reserva %s', booking.id)
    return Response(data, status=status.HTTP_201_CREATED)


@api_view(['GET'])
@permission_classes([AllowAny])
@throttle_classes([PublicQuoteRateThrottle])
def public_quote(request):
    serializer = PublicQuoteSerializer(data=request.query_params)
    serializer.is_valid(raise_exception=True)
    return Response(serializer.quote())


@api_view(['GET'])
@permission_classes([AllowAny])
def property_ical_export(request, pk):
    property_obj = get_object_or_404(Property, pk=pk, is_active=True)
    lines = [
        'BEGIN:VCALENDAR',
        'VERSION:2.0',
        'PRODID:-//Apartments PMS//Booking Calendar//EN',
    ]
    bookings = property_obj.bookings.exclude(status='CANCELLED')
    channel = (request.query_params.get('canal') or '').upper()
    if channel:
        bookings = bookings.exclude(notes__contains=f'[{channel} ')
    for booking in bookings:
        lines.extend([
            'BEGIN:VEVENT',
            f'UID:booking-{booking.id}@apartments-pms',
            f'DTSTART;VALUE=DATE:{booking.check_in.strftime("%Y%m%d")}',
            f'DTEND;VALUE=DATE:{booking.check_out.strftime("%Y%m%d")}',
            'SUMMARY:Reserved',
            'END:VEVENT',
        ])
    # Las reservas ya salen arriba; aquí solo los bloqueos manuales o importados.
    # Con ?canal=AIRBNB (o BOOKING…) no se devuelve a cada canal lo que vino de él.
    blocks = property_obj.calendar_blocks.filter(booking__isnull=True)
    if channel:
        own_ids = property_obj.channel_connections.filter(channel=channel).values_list('id', flat=True)
        blocks = blocks.exclude(ical_notes_q(own_ids))
    for block in blocks:
        lines.extend([
            'BEGIN:VEVENT',
            f'UID:block-{block.id}@apartments-pms',
            f'DTSTART;VALUE=DATE:{block.start_date.strftime("%Y%m%d")}',
            f'DTEND;VALUE=DATE:{(block.end_date + timedelta(days=1)).strftime("%Y%m%d")}',
            f'SUMMARY:{block.reason}',
            'END:VEVENT',
        ])
    lines.append('END:VCALENDAR')
    return HttpResponse('\r\n'.join(lines), content_type='text/calendar')


@api_view(['POST'])
@permission_classes([AllowAny])
@throttle_classes([ContactRateThrottle])
def public_contact(request):
    serializer = ContactRequestSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    serializer.save()
    return Response({'ok': True}, status=status.HTTP_201_CREATED)


@api_view(['POST'])
@permission_classes([AllowAny])
def n8n_inbound(request):
    # Sin secreto configurado el endpoint queda cerrado; con él, solo entra quien lo conozca.
    expected = getattr(settings, 'N8N_INBOUND_SECRET', '')
    received = request.headers.get('X-Apartments-Secret', '')
    if not expected or not hmac.compare_digest(received, expected):
        return Response({'detail': 'Forbidden.'}, status=status.HTTP_403_FORBIDDEN)
    event = request.data.get('event', 'CUSTOM')
    payload = request.data.get('payload', request.data)
    AutomationEvent.objects.create(event=event, payload=payload, status='RECEIVED')
    return Response({'ok': True})


def trigger_automation(event_name, payload):
    for webhook in AutomationWebhook.objects.filter(event=event_name, is_active=True):
        dispatch_webhook(webhook, payload)


def dispatch_webhook(webhook, payload):
    event = AutomationEvent.objects.create(webhook=webhook, event=webhook.event, payload=payload, status='PENDING')
    try:
        body = json.dumps(payload, default=str).encode('utf-8')
        request = Request(webhook.url, data=body, method='POST', headers={
            'Content-Type': 'application/json',
            **({'X-Apartments-Secret': webhook.secret} if webhook.secret else {}),
        })
        with open_public_url(request, timeout=6, allow_private=settings.DEBUG) as response:
            event.response_status = response.status
            event.response_body = response.read().decode('utf-8', errors='ignore')[:2000]
            event.status = 'SENT'
    except (HTTPError, URLError, TimeoutError, ValueError) as exc:
        event.status = 'ERROR'
        event.response_body = str(exc)
    event.save()
    return event


def sync_connection(connection):
    """Importa el calendario iCal de un canal y deja constancia del resultado."""
    try:
        imported = import_ical_blocks(connection)
    except (URLError, HTTPError, ValueError, TimeoutError, OSError) as exc:
        connection.status = 'ERROR'
        connection.last_error = str(exc)[:500]
        connection.save(update_fields=['status', 'last_error'])
        return False, connection.last_error
    connection.last_sync_at = timezone.now()
    connection.status = 'CONNECTED'
    connection.last_error = ''
    connection.save(update_fields=['last_sync_at', 'status', 'last_error'])
    return True, imported


def refresh_stale_calendars(property_obj, max_age_minutes=20):
    """Antes de presupuestar o reservar, reimporta los calendarios externos de la
    propiedad que lleven más de `max_age_minutes` sin sincronizarse. Un fallo no
    bloquea la web: se usan los últimos bloqueos importados."""
    limit = timezone.now() - timedelta(minutes=max_age_minutes)
    stale = ChannelConnection.objects.filter(property=property_obj).exclude(ical_import_url='').exclude(status='PAUSED')
    for connection in stale:
        if connection.last_sync_at and connection.last_sync_at > limit:
            continue
        sync_connection(connection)


@api_view(['GET', 'POST'])
@authentication_classes([])
@permission_classes([AllowAny])
def cron_sync_ical(request):
    """Sincroniza todos los calendarios de Airbnb/Booking. Lo llama el cron de Vercel
    con `Authorization: Bearer <CRON_SECRET>`; sin ese secreto responde 404."""
    expected = getattr(settings, 'CRON_SECRET', '')
    provided = request.headers.get('Authorization', '').removeprefix('Bearer ').strip()
    if not expected or not hmac.compare_digest(provided, expected):
        return Response({'detail': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)
    results = []
    connections = ChannelConnection.objects.exclude(ical_import_url='').exclude(status='PAUSED').select_related('property')
    for connection in connections:
        ok, result = sync_connection(connection)
        results.append({'id': connection.id, 'property': connection.property.title, 'channel': connection.channel, 'ok': ok, 'result': result})
    return Response({'synced': sum(r['ok'] for r in results), 'failed': sum(not r['ok'] for r in results), 'results': results})


def import_ical_blocks(connection):
    request = Request(connection.ical_import_url, headers={'User-Agent': 'ApartmentsPMS/1.0'})
    with open_public_url(request, timeout=12, allow_private=settings.DEBUG) as response:
        content = response.read().decode('utf-8', errors='ignore')

    # Se leen todos los eventos antes de tocar la base de datos: si el archivo está
    # mal formado no se pierden los bloqueos anteriores.
    channel_label = dict(connection.CHANNEL_CHOICES).get(connection.channel, connection.channel.title())
    imported = list(connection.property.bookings.exclude(status='CANCELLED').filter(
        notes__contains=f'[{connection.channel} ',
    ).values_list('check_in', 'check_out', 'notes'))

    blocks = []
    for raw_event in content.split('BEGIN:VEVENT')[1:]:
        start = extract_ical_date(raw_event, 'DTSTART')
        end = extract_ical_date(raw_event, 'DTEND') or start
        if not start or not end:
            continue
        # En iCal DTEND es exclusivo; los bloqueos del calendario terminan en su último día.
        end = max(start, end - timedelta(days=1))
        kind, code = classify_ical_event(raw_event)
        # Ya está en el CRM como reserva (mismo código, o las mismas fechas): no se duplica.
        if any(
            (code and f'[{connection.channel} {code}]' in (notes or ''))
            or (check_in <= start and end < check_out)
            for check_in, check_out, notes in imported
        ):
            continue
        if kind == 'BLOCKED':
            label = f'Cerrado en {channel_label}'
        else:
            label = f'Reserva {channel_label} {code}' if code else f'Reserva {channel_label}'
        blocks.append((start, end, kind, ical_note(connection.id, label)))

    with transaction.atomic():
        CalendarBlock.objects.filter(ical_notes_q([connection.id]), property=connection.property, booking__isnull=True).delete()
        CalendarBlock.objects.bulk_create([
            CalendarBlock(property=connection.property, start_date=start, end_date=end, reason=kind, notes=note)
            for start, end, kind, note in blocks
        ])
    return len(blocks)


ICAL_CLOSED_WORDS = ('not available', 'no disponible', 'closed', 'cerrado', 'blocked', 'bloqueado', 'unavailable')
ICAL_CODE = re.compile(r'\b(HM[A-Z0-9]{8})\b')


def ical_field(raw_event, field):
    """Valor de un campo del evento, deshaciendo el plegado de líneas de iCal."""
    unfolded = re.sub(r'\r?\n[ \t]', '', raw_event)
    for line in unfolded.splitlines():
        if line.split(';', 1)[0].split(':', 1)[0] == field:
            return line.split(':', 1)[-1].replace('\\n', '\n').replace('\\,', ',').strip()
    return ''


def classify_ical_event(raw_event):
    """('BOOKING', código) si el canal lo marca como reserva; ('BLOCKED', '') si son fechas cerradas."""
    summary = ical_field(raw_event, 'SUMMARY').lower()
    if any(word in summary for word in ICAL_CLOSED_WORDS):
        return 'BLOCKED', ''
    match = ICAL_CODE.search(ical_field(raw_event, 'DESCRIPTION')) or ICAL_CODE.search(ical_field(raw_event, 'UID').upper())
    return 'BOOKING', match.group(1) if match else ''


def extract_ical_date(raw_event, field):
    for line in raw_event.splitlines():
        if line.startswith(field):
            value = line.split(':', 1)[-1].strip()[:8]
            return timezone.datetime.strptime(value, '%Y%m%d').date()
    return None
