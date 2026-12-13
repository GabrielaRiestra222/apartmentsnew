from django.core.exceptions import ValidationError as DjangoValidationError
from decimal import Decimal
from django.db import transaction
from django.utils import timezone
from rest_framework import serializers

from bookings.models import Booking
from properties.models import Property
from properties.pricing import stay_quote
from common.tenancy import default_organization
from bookings.serializers import BookingSerializer
from clients.models import Client
from payments.models import BookingPayment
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


class ChannelConnectionSerializer(serializers.ModelSerializer):
    property_title = serializers.CharField(source='property.title', read_only=True)

    class Meta:
        model = ChannelConnection
        fields = '__all__'


class SeasonalRateSerializer(serializers.ModelSerializer):
    property_title = serializers.CharField(source='property.title', read_only=True)

    class Meta:
        model = SeasonalRate
        fields = '__all__'


class InboxMessageSerializer(serializers.ModelSerializer):
    booking_label = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = InboxMessage
        fields = '__all__'
        read_only_fields = ('organization',)

    def get_booking_label(self, obj):
        if not obj.booking:
            return ''
        return f'#{obj.booking_id} · {obj.booking.apartment.title}'


class GuestCheckInSerializer(serializers.ModelSerializer):
    class Meta:
        model = GuestCheckIn
        fields = '__all__'
        read_only_fields = ('completed_at',)

    def update(self, instance, validated_data):
        if validated_data.get('is_completed') and not instance.completed_at:
            validated_data['completed_at'] = timezone.now()
        return super().update(instance, validated_data)


class SmartLockCodeSerializer(serializers.ModelSerializer):
    property_title = serializers.CharField(source='property.title', read_only=True)

    class Meta:
        model = SmartLockCode
        fields = '__all__'


class DynamicPricingRuleSerializer(serializers.ModelSerializer):
    property_title = serializers.CharField(source='property.title', read_only=True)

    class Meta:
        model = DynamicPricingRule
        fields = '__all__'


class PaymentIntentSerializer(serializers.ModelSerializer):
    class Meta:
        model = PaymentIntent
        fields = '__all__'


class AutomationWebhookSerializer(serializers.ModelSerializer):
    class Meta:
        model = AutomationWebhook
        fields = '__all__'


class AutomationEventSerializer(serializers.ModelSerializer):
    class Meta:
        model = AutomationEvent
        fields = '__all__'



class HumanCheckMixin(serializers.Serializer):
    """Filtro anti-bots de los formularios públicos, sin captcha que moleste al huésped.

    - ``website``: campo trampa oculto; una persona nunca lo rellena.
    - ``form_ms``: milisegundos desde que se abrió el formulario; un bot lo envía al instante.
    """
    website = serializers.CharField(required=False, allow_blank=True, write_only=True)
    form_ms = serializers.IntegerField(required=False, min_value=0, write_only=True)

    MIN_FORM_MS = 2500
    HUMAN_ERROR = 'No hemos podido verificar el envío. Espera unos segundos y vuelve a intentarlo.'

    def check_human(self, attrs):
        if attrs.pop('website', ''):
            raise serializers.ValidationError(self.HUMAN_ERROR)
        form_ms = attrs.pop('form_ms', None)
        if form_ms is None or form_ms < self.MIN_FORM_MS:
            raise serializers.ValidationError(self.HUMAN_ERROR)


class PublicBookingSerializer(HumanCheckMixin):
    expected_total = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal('0'), required=False, write_only=True)
    property_id = serializers.IntegerField()
    guest_name = serializers.CharField(max_length=255)
    guest_email = serializers.EmailField()
    guest_phone = serializers.CharField(max_length=20, allow_blank=True, required=False)
    check_in = serializers.DateField()
    check_out = serializers.DateField()
    guests = serializers.IntegerField(min_value=1)

    DEPOSIT_PERCENT = Decimal('30.00')

    def validate(self, attrs):
        self.check_human(attrs)
        property_obj = Property.objects.filter(
            id=attrs['property_id'], is_published=True, is_active=True,
        ).first()
        if property_obj is None:
            raise serializers.ValidationError({'property_id': 'Property not available.'})

        nights = (attrs['check_out'] - attrs['check_in']).days
        if nights <= 0:
            raise serializers.ValidationError('Check-out must be after check-in.')
        if attrs['check_in'] < timezone.localdate():
            raise serializers.ValidationError({'check_in': 'Check-in cannot be in the past.'})
        if property_obj.min_nights and nights < property_obj.min_nights:
            raise serializers.ValidationError(f'Minimum stay is {property_obj.min_nights} nights.')
        if property_obj.max_guests and attrs['guests'] > property_obj.max_guests:
            raise serializers.ValidationError({'guests': f'Maximum {property_obj.max_guests} guests.'})

        from .views import refresh_stale_calendars
        from .stripe_checkout import release_unpaid_retry
        refresh_stale_calendars(property_obj)
        release_unpaid_retry(property_obj, attrs['guest_email'], attrs['check_in'], attrs['check_out'])

        # El precio lo fija el servidor con las tarifas de temporada; nunca se acepta el del navegador.
        total = stay_quote(property_obj, attrs['check_in'], attrs['check_out'], self.DEPOSIT_PERCENT)['total']
        candidate = Booking(
            apartment=property_obj, check_in=attrs['check_in'],
            check_out=attrs['check_out'], total_price=total,
        )
        try:
            candidate.clean()
        except DjangoValidationError as e:
            raise serializers.ValidationError(e.messages)

        attrs['property'] = property_obj
        attrs['total'] = total
        return attrs

    def create(self, validated_data):
        # Bloquear la propiedad durante la comprobación evita que dos reservas
        # simultáneas cojan las mismas fechas.
        with transaction.atomic():
            property_obj = Property.objects.select_for_update().get(pk=validated_data['property'].pk)
            current_total = stay_quote(property_obj, validated_data['check_in'], validated_data['check_out'], self.DEPOSIT_PERCENT)['total']
            expected_total = validated_data.get('expected_total')
            if expected_total is not None and current_total != expected_total:
                raise serializers.ValidationError({'expected_total': 'La tarifa ha cambiado. Consulta de nuevo el presupuesto antes de reservar.'})
            validated_data['total'] = current_total
            candidate = Booking(
                apartment=property_obj, check_in=validated_data['check_in'],
                check_out=validated_data['check_out'], total_price=validated_data['total'],
            )
            try:
                candidate.clean()
            except DjangoValidationError as e:
                raise serializers.ValidationError(e.messages)
            return self._create_booking(property_obj, validated_data)

    def _create_booking(self, property_obj, validated_data):
        name_parts = validated_data['guest_name'].split(' ', 1)
        client, _ = Client.objects.get_or_create(
            email=validated_data['guest_email'],
            organization=property_obj.organization,
            defaults={
                'first_name': name_parts[0][:150],
                'last_name': (name_parts[1] if len(name_parts) > 1 else '')[:150],
                'phone': validated_data.get('guest_phone', ''),
            },
        )
        booking = Booking.objects.create(
            apartment=property_obj,
            client=client,
            client_name=validated_data['guest_name'],
            client_email=validated_data['guest_email'],
            client_phone=validated_data.get('guest_phone', ''),
            check_in=validated_data['check_in'],
            check_out=validated_data['check_out'],
            total_price=validated_data['total'],
            num_guests=validated_data['guests'],
            status='PENDING',
            notes='Reserva creada desde la web directa.',
        )
        BookingPayment.objects.create(
            booking=booking,
            amount_due=(validated_data['total'] * self.DEPOSIT_PERCENT / Decimal('100')).quantize(Decimal('0.01')),
            due_date=timezone.localdate(),
            notes='Señal de reserva directa',
        )
        return booking

    def to_representation(self, instance):
        return BookingSerializer(instance).data


class ContactRequestSerializer(HumanCheckMixin):
    """Formulario de contacto de la landing."""
    name = serializers.CharField(max_length=255)
    email = serializers.EmailField()
    phone = serializers.CharField(max_length=40, allow_blank=True, required=False)
    guests = serializers.IntegerField(min_value=1, max_value=50, required=False)
    check_in = serializers.DateField(required=False)
    check_out = serializers.DateField(required=False)
    message = serializers.CharField(max_length=2000, allow_blank=True, required=False)

    def validate(self, attrs):
        self.check_human(attrs)
        check_in, check_out = attrs.get('check_in'), attrs.get('check_out')
        if check_in and check_out and check_out <= check_in:
            raise serializers.ValidationError({'check_out': 'Check-out must be after check-in.'})
        return attrs

    def create(self, data):
        lines = [f"Teléfono: {data['phone']}"] if data.get('phone') else []
        if data.get('check_in') and data.get('check_out'):
            lines.append(f"Fechas: {data['check_in']} → {data['check_out']}")
        if data.get('guests'):
            lines.append(f"Huéspedes: {data['guests']}")
        if data.get('message'):
            lines.append(data['message'])
        organization = default_organization()
        return InboxMessage.objects.create(
            organization=organization,
            channel='DIRECT',
            direction='INBOUND',
            sender=f"{data['name']} <{data['email']}>",
            client=Client.objects.filter(email=data['email'], organization=organization).first(),
            body='\n'.join(lines) or 'Solicitud de contacto sin mensaje.',
        )


class PublicQuoteSerializer(serializers.Serializer):
    """Presupuesto previo a la reserva: mismas validaciones, sin crear nada."""
    property_id = serializers.IntegerField()
    check_in = serializers.DateField()
    check_out = serializers.DateField()
    guests = serializers.IntegerField(min_value=1, required=False)

    def validate(self, attrs):
        property_obj = Property.objects.filter(
            id=attrs['property_id'], is_published=True, is_active=True,
        ).first()
        if property_obj is None:
            raise serializers.ValidationError({'property_id': 'Property not available.'})
        nights = (attrs['check_out'] - attrs['check_in']).days
        if nights <= 0:
            raise serializers.ValidationError('Check-out must be after check-in.')
        if attrs['check_in'] < timezone.localdate():
            raise serializers.ValidationError({'check_in': 'Check-in cannot be in the past.'})
        attrs['property'] = property_obj
        return attrs

    def quote(self):
        data = self.validated_data
        property_obj = data['property']
        nights = (data['check_out'] - data['check_in']).days
        problems = []
        if property_obj.min_nights and nights < property_obj.min_nights:
            problems.append(f'La estancia mínima es de {property_obj.min_nights} noches.')
        if data.get('guests') and property_obj.max_guests and data['guests'] > property_obj.max_guests:
            problems.append(f'Capacidad máxima: {property_obj.max_guests} huéspedes.')
        from .views import refresh_stale_calendars
        refresh_stale_calendars(property_obj)
        candidate = Booking(apartment=property_obj, check_in=data['check_in'], check_out=data['check_out'])
        try:
            candidate.clean()
        except DjangoValidationError as e:
            problems.extend(e.messages)
        result = stay_quote(property_obj, data['check_in'], data['check_out'], PublicBookingSerializer.DEPOSIT_PERCENT)
        result = {key: str(value) if isinstance(value, Decimal) else value for key, value in result.items()}
        from .stripe_checkout import stripe_enabled
        result.update(available=not problems, problems=problems, min_nights=property_obj.min_nights, online_payment=stripe_enabled())
        return result
