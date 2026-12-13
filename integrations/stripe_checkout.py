"""Cobro de la señal de reserva con Stripe Checkout.

Flujo:
1. La web crea la reserva (PENDING) con /api/public-booking/.
2. Si STRIPE_SECRET_KEY está configurada, se abre una sesión de Checkout por el
   importe de la señal y la respuesta incluye `checkout_url`.
3. Stripe avisa a /api/payments/stripe/webhook/ (firmado con STRIPE_WEBHOOK_SECRET):
   - checkout.session.completed + pagado -> pago registrado y reserva CONFIRMED.
   - checkout.session.expired -> la reserva sin pagar se cancela y libera las fechas.

El importe lo calcula siempre el servidor; el navegador nunca lo envía.
"""
import logging
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

logger = logging.getLogger(__name__)

CHECKOUT_MINUTES = 60


def stripe_enabled():
    return bool(getattr(settings, 'STRIPE_SECRET_KEY', ''))


def _stripe():
    import stripe

    stripe.api_key = settings.STRIPE_SECRET_KEY
    return stripe


def _apartment_photo(apartment):
    """Foto principal del piso para la pasarela (Stripe solo acepta URLs https públicas)."""
    image = apartment.images.order_by('-is_main', 'order', 'id').first()
    url = image.image if image else ''
    if url.startswith('/'):
        url = settings.PUBLIC_SITE_URL.rstrip('/') + url
    return [url] if url.startswith('https://') and len(url) <= 2048 else []


def create_deposit_checkout(booking):
    """Crea la sesión de Checkout de la señal. Devuelve la URL o '' si no se pudo."""
    from .models import PaymentIntent

    payment = booking.payments.filter(status='PENDING').order_by('id').first()
    if payment is None or payment.amount_due <= 0:
        return ''
    cents = int((payment.amount_due * Decimal('100')).quantize(Decimal('1')))
    site = settings.PUBLIC_SITE_URL
    page = f'{site}/apartments/{booking.apartment_id}'
    stripe = _stripe()
    session = stripe.checkout.Session.create(
        mode='payment',
        customer_email=booking.client_email or None,
        line_items=[{
            'quantity': 1,
            'price_data': {
                'currency': 'eur',
                'unit_amount': cents,
                'product_data': {
                    'name': f'Señal de reserva · {booking.apartment.title}',
                    'description': f'Del {booking.check_in:%d/%m/%Y} al {booking.check_out:%d/%m/%Y} · Reserva #{booking.id}',
                    'images': _apartment_photo(booking.apartment),
                },
            },
        }],
        metadata={'booking_id': str(booking.id), 'booking_payment_id': str(payment.id)},
        payment_intent_data={'metadata': {'booking_id': str(booking.id)}, 'description': f'Reserva #{booking.id}'},
        success_url=f'{page}?pago=ok&reserva={booking.id}',
        cancel_url=f'{page}?pago=cancelado&reserva={booking.id}',
        expires_at=int((timezone.now() + timedelta(minutes=CHECKOUT_MINUTES)).timestamp()),
        locale='es',
        submit_type='book',
        custom_text={
            'submit': {'message': 'Pagas ahora solo la señal; el resto se abona a la llegada. '
                                  'Te escribiremos en persona para darte la bienvenida.'},
        },
    )
    PaymentIntent.objects.create(
        booking=booking, provider='STRIPE', amount=payment.amount_due, currency='EUR',
        status='PENDING', checkout_url=session.url if len(session.url) <= 200 else '', external_id=session.id,
    )
    return session.url


def release_unpaid_retry(property_obj, email, check_in, check_out):
    """Si el mismo huésped vuelve a pedir las mismas fechas tras abandonar el pago,
    se cancela el intento anterior sin pagar para que no le bloquee sus propias fechas."""
    from bookings.models import Booking
    from .models import PaymentIntent

    previous = Booking.objects.filter(
        apartment=property_obj, client_email__iexact=email, check_in=check_in, check_out=check_out,
        status='PENDING', payment_intents__provider='STRIPE', payment_intents__status='PENDING',
    ).exclude(payment_intents__status='PAID').distinct()
    for booking in previous:
        for intent in booking.payment_intents.filter(provider='STRIPE', status='PENDING'):
            if stripe_enabled():
                try:
                    _stripe().checkout.Session.expire(intent.external_id)
                except Exception:  # ya caducada o inexistente: basta con marcarla aquí
                    logger.info('No se pudo caducar la sesión %s', intent.external_id)
            intent.status = 'CANCELLED'
            intent.save(update_fields=['status'])
        booking.status = 'CANCELLED'
        booking.notes = (booking.notes + '\nSustituida por un nuevo intento de pago.').strip()
        booking.save(update_fields=['status', 'notes'])


def _mark_paid(session):
    from bookings.models import Booking
    from payments.models import BookingPayment
    from .models import PaymentIntent

    with transaction.atomic():
        intent = PaymentIntent.objects.select_for_update().filter(provider='STRIPE', external_id=session['id']).first()
        if intent is None or intent.status == 'PAID':
            return  # desconocida o ya procesada (Stripe puede repetir el aviso)
        intent.status = 'PAID'
        intent.save(update_fields=['status'])
        paid = Decimal(session.get('amount_total') or 0) / Decimal('100')
        payment_id = (session.get('metadata') or {}).get('booking_payment_id')
        payment = BookingPayment.objects.filter(pk=payment_id, booking_id=intent.booking_id).first() if payment_id else None
        if payment is not None:
            payment.amount_paid = paid
            payment.payment_date = timezone.localdate()
            payment.payment_method = 'Stripe'
            payment.notes = (payment.notes + f' · Stripe {session.get("payment_intent") or session["id"]}')[:500]
            payment.save()
        booking = Booking.objects.select_for_update().get(pk=intent.booking_id)
        if booking.status == 'PENDING':
            booking.status = 'CONFIRMED'
            booking.notes = (booking.notes + f'\nSeñal pagada con Stripe ({paid} €).').strip()
            booking.save(update_fields=['status', 'notes'])


def _mark_expired(session):
    from bookings.models import Booking
    from .models import PaymentIntent

    with transaction.atomic():
        intent = PaymentIntent.objects.select_for_update().filter(provider='STRIPE', external_id=session['id']).first()
        if intent is None or intent.status != 'PENDING':
            return
        intent.status = 'CANCELLED'
        intent.save(update_fields=['status'])
        booking = Booking.objects.select_for_update().get(pk=intent.booking_id)
        still_unpaid = not booking.payment_intents.filter(status='PAID').exists()
        if booking.status == 'PENDING' and still_unpaid:
            booking.status = 'CANCELLED'
            booking.notes = (booking.notes + '\nCancelada: la señal no se pagó a tiempo.').strip()
            booking.save(update_fields=['status', 'notes'])


@csrf_exempt
@require_POST
def stripe_webhook(request):
    secret = getattr(settings, 'STRIPE_WEBHOOK_SECRET', '')
    if not (stripe_enabled() and secret):
        return HttpResponse(status=404)
    stripe = _stripe()
    try:
        event = stripe.Webhook.construct_event(request.body, request.headers.get('Stripe-Signature', ''), secret)
    except (ValueError, stripe.SignatureVerificationError):
        return HttpResponse(status=400)

    session = event['data']['object']
    if event['type'] in ('checkout.session.completed', 'checkout.session.async_payment_succeeded'):
        if session.get('payment_status') == 'paid':
            _mark_paid(session)
    elif event['type'] in ('checkout.session.expired', 'checkout.session.async_payment_failed'):
        _mark_expired(session)
    return JsonResponse({'received': True})
