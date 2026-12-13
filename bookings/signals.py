from decimal import Decimal
from django.db.models.signals import post_save, pre_delete
from django.dispatch import receiver
from django.apps import apps


@receiver(post_save, sender='bookings.Booking')
def booking_autocreate_client(sender, instance, created, **kwargs):
    if instance.client_id is not None or not instance.client_email:
        return

    Client = apps.get_model('clients', 'Client')
    client, _ = Client.objects.get_or_create(
        email=instance.client_email,
        organization=instance.apartment.organization,
        defaults={
            'first_name': instance.client_name.split()[0] if instance.client_name else '',
            'last_name': ' '.join(instance.client_name.split()[1:]) if instance.client_name else '',
            'phone': instance.client_phone,
        },
    )
    # Use update() to avoid re-triggering the signal
    sender.objects.filter(pk=instance.pk).update(client=client)


@receiver(post_save, sender='bookings.Booking')
def booking_post_save(sender, instance, created, **kwargs):
    CalendarBlock = apps.get_model('property_calendar', 'CalendarBlock')
    CleaningTask = apps.get_model('cleaning', 'CleaningTask')
    Transaction = apps.get_model('accounting', 'Transaction')

    # Una reserva cancelada libera fechas y deja de contar como ingreso.
    if instance.status == 'CANCELLED':
        CalendarBlock.objects.filter(booking=instance).delete()
        CleaningTask.objects.filter(booking=instance, status='PENDING').delete()
        Transaction.objects.filter(booking=instance).update(is_void=True)
        return

    # Bloqueo de calendario: se crea o se actualiza con cada cambio de la reserva.
    CalendarBlock.objects.update_or_create(
        booking=instance,
        defaults={
            'property': instance.apartment,
            'start_date': instance.check_in,
            'end_date': instance.check_out,
            'reason': 'BOOKING',
        },
    )

    # Reprogramar solo tareas pendientes; conservar el trabajo ya iniciado.
    if instance.status == 'CONFIRMED':
        CleaningTask.objects.filter(booking=instance, status='PENDING').update(
            property=instance.apartment,
            scheduled_date=instance.check_out,
        )
        CleaningTask.objects.get_or_create(
            booking=instance,
            defaults={
                'property': instance.apartment,
                'scheduled_date': instance.check_out,
                'status': 'PENDING',
            },
        )

    # Contabilidad: el ingreso (y la comisión de la agencia, si hay) se crean con la
    # reserva y se mantienen al día cuando cambian precio, fechas, apartamento o agencia.
    # Si la reserva estaba cancelada, los movimientos anulados se recuperan.
    sync_transaction(
        Transaction, instance, 'INCOME', 'Booking payment', instance.total_price,
    )
    if instance.agency_id:
        commission = (
            instance.total_price
            * Decimal(str(instance.agency.commission_percentage))
            / Decimal('100')
        )
        sync_transaction(Transaction, instance, 'EXPENSE', 'Agency commission', commission)
    else:
        Transaction.objects.filter(
            booking=instance, subcategory='Agency commission', is_void=False,
        ).update(is_void=True)


def sync_transaction(Transaction, booking, category, subcategory, amount):
    values = {
        'property': booking.apartment,
        'amount': amount,
        'date': booking.check_in,
        'is_void': False,
    }
    transaction = Transaction.objects.filter(
        booking=booking, category=category, subcategory=subcategory,
    ).first()
    if transaction is None:
        Transaction.objects.create(
            booking=booking, category=category, subcategory=subcategory, **values,
        )
        return
    for field, value in values.items():
        setattr(transaction, field, value)
    transaction.save()


@receiver(pre_delete, sender='bookings.Booking')
def booking_pre_delete(sender, instance, **kwargs):
    # Al borrar una reserva se borra su bloqueo: si no, el bloqueo quedaría huérfano
    # (la relación es SET_NULL) y seguiría ocupando esas fechas como un bloqueo manual.
    CalendarBlock = apps.get_model('property_calendar', 'CalendarBlock')
    CalendarBlock.objects.filter(booking=instance).delete()
