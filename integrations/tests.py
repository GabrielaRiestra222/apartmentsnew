import json
from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from bookings.models import Booking
from integrations.models import ChannelConnection, PaymentIntent
from organizations.models import Organization
from property_calendar.models import CalendarBlock
from properties.models import Property


class SeasonPricingTests(TestCase):
    def test_monthly_tariff_is_used_for_long_stays(self):
        from datetime import timedelta
        from django.utils import timezone
        from organizations.models import Organization
        from properties.models import Property
        from rest_framework.test import APIClient

        org = Organization.objects.create(name='Org')
        prop = Property.objects.create(
            title='Ático', price_per_night=50, cleaning_fee=70, max_guests=3, min_nights=14,
            organization=org, is_published=True, is_active=True,
            equipment={'price_1_month': ['1200'], 'price_15_days': ['700']},
        )
        start = timezone.localdate() + timedelta(days=10)
        response = APIClient().get('/api/public-quote/', {
            'property_id': prop.pk, 'check_in': start, 'check_out': start + timedelta(days=30),
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['total'], '1270.00')  # 1200 del mes + 70 de limpieza
        self.assertTrue(response.json()['available'])

        short = APIClient().get('/api/public-quote/', {
            'property_id': prop.pk, 'check_in': start, 'check_out': start + timedelta(days=5),
        })
        self.assertFalse(short.json()['available'])


class StayQuoteBoundaryTests(TestCase):
    def setUp(self):
        from datetime import timedelta
        from django.utils import timezone
        from organizations.models import Organization
        from properties.models import Property
        self.start = timezone.localdate() + timedelta(days=10)
        self.prop = Property.objects.create(
            title='Prueba tarifas', price_per_night=50, cleaning_fee=20,
            max_guests=3, organization=Organization.objects.create(name='Pruebas'),
            is_published=True, is_active=True,
            equipment={
                'price_15_days': ['700'], 'price_1_month': ['1200'],
                'price_2_months': ['1150'], 'price_3_5_months': ['1100'],
                'price_6_months': ['1050'],
            },
        )

    def test_tier_boundaries_and_partial_months(self):
        from datetime import timedelta
        from properties.pricing import stay_quote
        expected = {14: '700.00', 15: '700.00', 29: '1353.33', 30: '1200.00',
                    59: '2360.00', 60: '2300.00', 89: '3411.67', 90: '3300.00',
                    179: '6563.33', 180: '6300.00', 181: '6335.00'}
        for nights, lodging in expected.items():
            with self.subTest(nights=nights):
                quote = stay_quote(self.prop, self.start, self.start + timedelta(days=nights))
                self.assertEqual(str(quote['lodging']), lodging)
                self.assertEqual(quote['total'], quote['lodging'] + 20)

    def test_missing_and_invalid_tier_falls_back(self):
        from datetime import timedelta
        from properties.pricing import stay_quote
        for value in ['', 'NaN', 'Infinity', '-1', 'invalid']:
            with self.subTest(value=value):
                self.prop.equipment['price_2_months'] = [value]
                quote = stay_quote(self.prop, self.start, self.start + timedelta(days=60))
                self.assertEqual(str(quote['lodging']), '2400.00')

    def test_quote_total_matches_booking_and_deposit(self):
        from datetime import timedelta
        from rest_framework.test import APIClient
        from payments.models import BookingPayment
        client = APIClient()
        dates = {'property_id': self.prop.id, 'check_in': str(self.start),
                 'check_out': str(self.start + timedelta(days=30)), 'guests': 2}
        quote = client.get('/api/public-quote/', dates).json()
        response = client.post('/api/public-booking/', {
            **dates, 'form_ms': 5000, 'guest_name': 'Prueba Reserva', 'guest_email': 'prueba@example.com',
            'expected_total': quote['total'], 'total_price': '1.00',
        }, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(str(response.data['total_price']), quote['total'])
        self.assertEqual(str(BookingPayment.objects.get().amount_due), quote['deposit'])

    def test_changed_price_rejects_booking_without_side_effects(self):
        from datetime import timedelta
        from rest_framework.test import APIClient
        from bookings.models import Booking
        response = APIClient().post('/api/public-booking/', {
            'form_ms': 5000, 'property_id': self.prop.id, 'check_in': str(self.start),
            'check_out': str(self.start + timedelta(days=30)), 'guests': 2,
            'guest_name': 'Prueba Reserva', 'guest_email': 'prueba@example.com',
            'expected_total': '1.00',
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Booking.objects.exists())


class StripeAndCalendarSyncTests(TestCase):
    def setUp(self):
        cache.clear()
        self.org = Organization.objects.create(name='Org', contact_email='o@example.com')
        self.prop = Property.objects.create(
            organization=self.org, title='Rua 141', description='x', location='Salamanca',
            price_per_night='100.00', max_guests=2, is_active=True, is_published=True,
        )
        self.start = date.today() + timedelta(days=20)
        self.end = self.start + timedelta(days=3)

    def _book(self):
        return APIClient().post('/api/public-booking/', {
            'form_ms': 5000, 'property_id': self.prop.id, 'guest_name': 'Ana Ruiz', 'guest_email': 'ana@example.com',
            'check_in': str(self.start), 'check_out': str(self.end), 'guests': 2,
        }, format='json')

    # -- Stripe
    def test_booking_without_stripe_key_has_no_checkout(self):
        response = self._book()
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['checkout_url'], '')

    @override_settings(STRIPE_SECRET_KEY='sk_test_x', PUBLIC_SITE_URL='https://site.test')
    def test_booking_opens_checkout_for_server_side_deposit(self):
        session = mock.MagicMock(id='cs_test_1', url='https://checkout.stripe.com/c/pay/cs_test_1')
        with mock.patch('stripe.checkout.Session.create', return_value=session) as create:
            response = self._book()
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['checkout_url'], session.url)
        kwargs = create.call_args.kwargs
        booking = Booking.objects.get()
        deposit = booking.payments.get().amount_due
        self.assertEqual(kwargs['line_items'][0]['price_data']['unit_amount'], int(deposit * 100))
        self.assertEqual(kwargs['metadata']['booking_id'], str(booking.id))
        self.assertTrue(kwargs['success_url'].startswith(f'https://site.test/apartments/{self.prop.id}?pago=ok'))
        self.assertTrue(PaymentIntent.objects.filter(external_id='cs_test_1', status='PENDING').exists())

    @override_settings(STRIPE_SECRET_KEY='sk_test_x')
    def test_stripe_failure_still_records_booking(self):
        with mock.patch('stripe.checkout.Session.create', side_effect=RuntimeError('down')):
            response = self._book()
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['checkout_url'], '')
        self.assertEqual(Booking.objects.count(), 1)

    def _webhook(self, event_type, session):
        event = {'type': event_type, 'data': {'object': session}}
        with mock.patch('stripe.Webhook.construct_event', return_value=event):
            return APIClient().post('/api/payments/stripe/webhook/', data=json.dumps(event), content_type='application/json', HTTP_STRIPE_SIGNATURE='t=1,v1=x')

    @override_settings(STRIPE_SECRET_KEY='sk_test_x', STRIPE_WEBHOOK_SECRET='whsec_x')
    def test_paid_webhook_confirms_booking_once(self):
        session = mock.MagicMock(id='cs_test_2', url='https://checkout.stripe.com/x')
        with mock.patch('stripe.checkout.Session.create', return_value=session):
            self._book()
        booking = Booking.objects.get()
        payment = booking.payments.get()
        paid = {'id': 'cs_test_2', 'payment_status': 'paid', 'amount_total': int(payment.amount_due * 100),
                'payment_intent': 'pi_1', 'metadata': {'booking_payment_id': str(payment.id)}}
        self.assertEqual(self._webhook('checkout.session.completed', paid).status_code, 200)
        self.assertEqual(self._webhook('checkout.session.completed', paid).status_code, 200)  # repetido
        booking.refresh_from_db(); payment.refresh_from_db()
        self.assertEqual(booking.status, 'CONFIRMED')
        self.assertEqual(payment.status, 'PAID')
        self.assertEqual(payment.amount_paid, payment.amount_due)
        self.assertEqual(booking.notes.count('Señal pagada'), 1)

    @override_settings(STRIPE_SECRET_KEY='sk_test_x', STRIPE_WEBHOOK_SECRET='whsec_x')
    def test_expired_checkout_releases_dates(self):
        session = mock.MagicMock(id='cs_test_3', url='https://checkout.stripe.com/x')
        with mock.patch('stripe.checkout.Session.create', return_value=session):
            self._book()
        self._webhook('checkout.session.expired', {'id': 'cs_test_3', 'payment_status': 'unpaid'})
        self.assertEqual(Booking.objects.get().status, 'CANCELLED')
        again = mock.MagicMock(id='cs_test_4', url='https://checkout.stripe.com/y')
        with mock.patch('stripe.checkout.Session.create', return_value=again):
            self.assertEqual(self._book().status_code, 201)  # las fechas vuelven a estar libres

    @override_settings(STRIPE_SECRET_KEY='sk_test_x')
    def test_guest_can_retry_after_abandoning_payment(self):
        first = mock.MagicMock(id='cs_a', url='https://checkout.stripe.com/a')
        second = mock.MagicMock(id='cs_b', url='https://checkout.stripe.com/b')
        with mock.patch('stripe.checkout.Session.create', side_effect=[first, second]), \
                mock.patch('stripe.checkout.Session.expire') as expire:
            self.assertEqual(self._book().status_code, 201)
            retry = self._book()
        self.assertEqual(retry.status_code, 201)
        self.assertEqual(retry.data['checkout_url'], second.url)
        expire.assert_called_once_with('cs_a')
        self.assertEqual(sorted(Booking.objects.values_list('status', flat=True)), ['CANCELLED', 'PENDING'])
        # Otro huésped no puede quitarle las fechas a una reserva pendiente.
        other = APIClient().post('/api/public-booking/', {
            'form_ms': 5000, 'property_id': self.prop.id, 'guest_name': 'Luis', 'guest_email': 'luis@example.com',
            'check_in': str(self.start), 'check_out': str(self.end), 'guests': 1,
        }, format='json')
        self.assertEqual(other.status_code, 400)

    @override_settings(STRIPE_SECRET_KEY='sk_test_x', STRIPE_WEBHOOK_SECRET='whsec_x')
    def test_webhook_rejects_bad_signature(self):
        response = APIClient().post('/api/payments/stripe/webhook/', data='{}', content_type='application/json', HTTP_STRIPE_SIGNATURE='bad')
        self.assertEqual(response.status_code, 400)

    def test_webhook_hidden_without_configuration(self):
        self.assertEqual(APIClient().post('/api/payments/stripe/webhook/', data='{}', content_type='application/json').status_code, 404)

    # -- Calendarios de Airbnb / Booking
    def _feed(self, body=b'BEGIN:VCALENDAR\nBEGIN:VEVENT\nDTSTART;VALUE=DATE:20300110\nDTEND;VALUE=DATE:20300112\nEND:VEVENT\nEND:VCALENDAR'):
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = body
        return response

    @override_settings(CRON_SECRET='cron-secret')
    def test_cron_sync_requires_secret_and_syncs_all(self):
        ChannelConnection.objects.create(property=self.prop, channel='AIRBNB', external_listing_id='a', ical_import_url='https://example.com/a.ics')
        ChannelConnection.objects.create(property=self.prop, channel='BOOKING', external_listing_id='b', ical_import_url='https://example.com/b.ics', status='PAUSED')
        self.assertEqual(APIClient().get('/api/system/sync-ical/').status_code, 404)
        self.assertEqual(APIClient().get('/api/system/sync-ical/', HTTP_AUTHORIZATION='Bearer wrong').status_code, 404)
        with mock.patch('integrations.views.open_public_url', return_value=self._feed()):
            response = APIClient().get('/api/system/sync-ical/', HTTP_AUTHORIZATION='Bearer cron-secret')
        self.assertEqual(response.status_code, 200)
        self.assertEqual((response.data['synced'], response.data['failed']), (1, 0))
        self.assertEqual(ChannelConnection.objects.get(channel='AIRBNB').status, 'CONNECTED')

    def test_quote_refreshes_stale_calendar_and_blocks_dates(self):
        ChannelConnection.objects.create(property=self.prop, channel='AIRBNB', external_listing_id='a', ical_import_url='https://example.com/a.ics')
        feed = f'BEGIN:VCALENDAR\nBEGIN:VEVENT\nDTSTART;VALUE=DATE:{self.start:%Y%m%d}\nDTEND;VALUE=DATE:{self.end:%Y%m%d}\nEND:VEVENT\nEND:VCALENDAR'.encode()
        with mock.patch('integrations.views.open_public_url', return_value=self._feed(feed)) as fetch:
            quote = APIClient().get('/api/public-quote/', {'property_id': self.prop.id, 'check_in': str(self.start), 'check_out': str(self.end)})
            APIClient().get('/api/public-quote/', {'property_id': self.prop.id, 'check_in': str(self.start), 'check_out': str(self.end)})
        self.assertEqual(fetch.call_count, 1)  # la segunda vez el calendario está reciente
        self.assertFalse(quote.data['available'])
        self.assertEqual(self._book().status_code, 400)

    def test_export_skips_blocks_imported_from_same_channel(self):
        airbnb = ChannelConnection.objects.create(property=self.prop, channel='AIRBNB', external_listing_id='a')
        booking_com = ChannelConnection.objects.create(property=self.prop, channel='BOOKING', external_listing_id='b')
        CalendarBlock.objects.create(property=self.prop, start_date=date(2030, 1, 1), end_date=date(2030, 1, 2), reason='BOOKING', notes=f'iCal:{airbnb.id}')
        CalendarBlock.objects.create(property=self.prop, start_date=date(2030, 2, 1), end_date=date(2030, 2, 2), reason='BOOKING', notes=f'iCal:{booking_com.id}')
        body = APIClient().get(f'/api/properties/{self.prop.id}/ical/?canal=airbnb').content.decode()
        self.assertNotIn('20300101', body)
        self.assertIn('20300201', body)
        full = APIClient().get(f'/api/properties/{self.prop.id}/ical/').content.decode()
        self.assertIn('20300101', full)


class ChannelReservationImportTests(TestCase):
    """CSV de Airbnb/Booking → clientes y reservas confirmadas en el CRM."""

    def setUp(self):
        from django.contrib.auth import get_user_model
        self.org = Organization.objects.create(name='Org', contact_email='o@example.com')
        self.other_org = Organization.objects.create(name='Otra', contact_email='x@example.com')
        common = dict(description='x', location='Salamanca', price_per_night='50.00', max_guests=2, is_active=True)
        self.sp29 = Property.objects.create(organization=self.org, title='Balcones', address='Calle San Pablo, 29, 2 A, 37008 Salamanca', **common)
        self.rua = Property.objects.create(organization=self.org, title='Mirador de la Rua', address='Calle Rua Mayor, 14, 2 A', **common)
        self.foreign = Property.objects.create(organization=self.other_org, title='Ajeno', address='Calle San Pablo, 29, 2 A', **common)
        user = get_user_model().objects.create_user(username='m', password='x', role='MANAGER', organization=self.org)
        self.api = APIClient()
        self.api.force_authenticate(user)
        self.start = date.today() + timedelta(days=30)
        self.end = self.start + timedelta(days=42)

    def _csv(self, code='HMAAA111', listing='SP 29-2°A', status='Confirmada', phone='+34 600 111 222'):
        return (
            'Código de confirmación;Estado;Nombre del huésped;Contacto;Nº de adultos;Fecha de inicio;'
            'Fecha de finalización;Anuncio;Ganancias\n'
            f'{code};{status};António Correia;{phone};2;{self.start:%d/%m/%Y};{self.end:%d/%m/%Y};{listing};1.383,00 €\n'
        )

    def _post(self, csv_text, **extra):
        return self.api.post('/api/channel-connections/import-reservations/', {'channel': 'AIRBNB', 'csv': csv_text, **extra}, format='json')

    def test_creates_client_and_confirmed_booking_matched_by_listing_code(self):
        ChannelConnection.objects.create(property=self.sp29, channel='AIRBNB', ical_import_url='https://a.test/x.ics')
        connection = ChannelConnection.objects.get()
        CalendarBlock.objects.create(property=self.sp29, start_date=self.start, end_date=self.end - timedelta(days=1),
                                     reason='BOOKING', notes=f'iCal:{connection.id}')
        response = self._post(self._csv())
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['summary']['created'], 1)
        booking = Booking.objects.get()
        self.assertEqual(booking.apartment, self.sp29)
        self.assertEqual(booking.status, 'CONFIRMED')
        self.assertEqual(booking.total_price, Decimal('1383.00'))
        self.assertEqual(booking.num_guests, 2)
        self.assertIn('[AIRBNB HMAAA111]', booking.notes)
        self.assertEqual(booking.client.first_name, 'António')
        self.assertEqual(booking.client.phone, '+34 600 111 222')
        self.assertEqual(booking.source.name, 'Airbnb')
        # El bloqueo iCal de esas fechas lo sustituye la propia reserva.
        self.assertFalse(CalendarBlock.objects.filter(notes__startswith='iCal:').exists())

    def test_reimport_updates_instead_of_duplicating_and_cancellation_frees_dates(self):
        self._post(self._csv())
        response = self._post(self._csv(phone='+34 600 111 222'))
        self.assertEqual(response.data['summary']['updated'], 1)
        self.assertEqual(Booking.objects.count(), 1)
        response = self._post(self._csv(status='Cancelada por el huésped'))
        self.assertEqual(response.data['summary']['cancelled'], 1)
        self.assertEqual(Booking.objects.get().status, 'CANCELLED')

    def test_dry_run_saves_nothing(self):
        response = self._post(self._csv(), dry_run=True)
        self.assertEqual(response.data['summary']['created'], 1)
        self.assertEqual(Booking.objects.count(), 0)

    def test_unknown_listing_is_returned_and_manual_link_is_remembered(self):
        response = self._post(self._csv(listing='Apartamento N7 de un dormitorio'))
        self.assertEqual(response.data['summary']['unmatched'], 1)
        self.assertEqual(response.data['unmatched_listings'][0]['listing'], 'Apartamento N7 de un dormitorio')
        response = self._post(self._csv(listing='Apartamento N7 de un dormitorio'),
                              mapping={'Apartamento N7 de un dormitorio': self.rua.id})
        self.assertEqual(response.data['summary']['created'], 1)
        self.assertEqual(Booking.objects.get().apartment, self.rua)
        # La segunda vez ya no hace falta enlazarlo.
        response = self._post(self._csv(code='HMBBB222', listing='Apartamento N7 de un dormitorio'))
        self.assertEqual(response.data['summary']['errors'], 1)  # mismas fechas: el piso ya está ocupado
        self.assertEqual(response.data['results'][0]['property_id'], self.rua.id)

    def test_cannot_import_into_another_organization(self):
        response = self._post(self._csv(), mapping={'SP 29-2°A': self.foreign.id})
        self.assertEqual(Booking.objects.get().apartment, self.sp29)

    def test_ical_sync_skips_dates_of_imported_reservation(self):
        from integrations.views import import_ical_blocks
        self._post(self._csv())
        connection = ChannelConnection.objects.create(property=self.sp29, channel='AIRBNB', ical_import_url='https://a.test/x.ics')
        ics = (f'BEGIN:VCALENDAR\nBEGIN:VEVENT\nDTSTART;VALUE=DATE:{self.start:%Y%m%d}\nDTEND;VALUE=DATE:{self.end:%Y%m%d}\nEND:VEVENT\n'
               f'BEGIN:VEVENT\nDTSTART;VALUE=DATE:{self.end + timedelta(days=5):%Y%m%d}\nDTEND;VALUE=DATE:{self.end + timedelta(days=9):%Y%m%d}\nEND:VEVENT\nEND:VCALENDAR')
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = ics.encode()
        with mock.patch('integrations.views.open_public_url', return_value=response):
            self.assertEqual(import_ical_blocks(connection), 1)
        export = APIClient().get(f'/api/properties/{self.sp29.id}/ical/?canal=AIRBNB').content.decode()
        self.assertNotIn('booking-', export)

    def test_ical_blocks_say_what_they_are(self):
        from integrations.views import import_ical_blocks
        connection = ChannelConnection.objects.create(property=self.sp29, channel='AIRBNB', ical_import_url='https://a.test/x.ics')
        day = self.end + timedelta(days=20)
        ics = ('BEGIN:VCALENDAR\n'
               f'BEGIN:VEVENT\nDTSTART;VALUE=DATE:{day:%Y%m%d}\nDTEND;VALUE=DATE:{day + timedelta(days=4):%Y%m%d}\nSUMMARY:Reserved\n'
               'DESCRIPTION:Reservation URL: https://www.airbnb.com/hosting/reservations/details/HMZZZ99999\\nPhone Num\n ber (Last 4 Digits): 1234\nEND:VEVENT\n'
               f'BEGIN:VEVENT\nDTSTART;VALUE=DATE:{day + timedelta(days=10):%Y%m%d}\nDTEND;VALUE=DATE:{day + timedelta(days=12):%Y%m%d}\nSUMMARY:Airbnb (Not available)\nEND:VEVENT\n'
               'END:VCALENDAR')
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = ics.encode()
        with mock.patch('integrations.views.open_public_url', return_value=response):
            self.assertEqual(import_ical_blocks(connection), 2)
            self.assertEqual(import_ical_blocks(connection), 2)  # al resincronizar se reemplazan, no se duplican
        blocks = {block.reason: block.notes for block in CalendarBlock.objects.filter(property=self.sp29, booking__isnull=True)}
        self.assertEqual(blocks['BOOKING'], f'iCal:{connection.id} · Reserva Airbnb HMZZZ99999')
        self.assertEqual(blocks['BLOCKED'], f'iCal:{connection.id} · Cerrado en Airbnb')
        export = APIClient().get(f'/api/properties/{self.sp29.id}/ical/?canal=AIRBNB').content.decode()
        self.assertNotIn('block-', export)

    def test_requires_staff(self):
        response = APIClient().post('/api/channel-connections/import-reservations/', {'channel': 'AIRBNB', 'csv': self._csv()}, format='json')
        self.assertIn(response.status_code, (401, 403))


class PublicFormBotTests(TestCase):
    def setUp(self):
        cache.clear()
        org = Organization.objects.create(name='Org', contact_email='o@example.com')
        self.prop = Property.objects.create(
            organization=org, title='Rua', description='x', location='Salamanca',
            price_per_night='100.00', max_guests=2, is_active=True, is_published=True,
        )
        start = date.today() + timedelta(days=20)
        self.payload = {'property_id': self.prop.id, 'guest_name': 'Ana', 'guest_email': 'ana@example.com',
                        'check_in': str(start), 'check_out': str(start + timedelta(days=3)), 'guests': 1}

    def test_honeypot_blocks_booking(self):
        response = APIClient().post('/api/public-booking/', {**self.payload, 'form_ms': 9000, 'website': 'spam.biz'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Booking.objects.count(), 0)

    def test_instant_or_missing_timing_blocks_booking(self):
        for extra in ({}, {'form_ms': 300}):
            response = APIClient().post('/api/public-booking/', {**self.payload, **extra}, format='json')
            self.assertEqual(response.status_code, 400)
        self.assertEqual(Booking.objects.count(), 0)

    def test_human_booking_passes(self):
        response = APIClient().post('/api/public-booking/', {**self.payload, 'form_ms': 8000, 'website': ''}, format='json')
        self.assertEqual(response.status_code, 201)

    def test_contact_form_is_protected_too(self):
        response = APIClient().post('/api/contact/', {'name': 'Bot', 'email': 'b@example.com', 'website': 'x', 'form_ms': 9000}, format='json')
        self.assertEqual(response.status_code, 400)


class BookingDeletionFreesDatesTests(TestCase):
    def test_deleting_booking_removes_its_calendar_block(self):
        org = Organization.objects.create(name='Org', contact_email='o@example.com')
        prop = Property.objects.create(organization=org, title='P', description='x', location='S',
                                       price_per_night='50.00', max_guests=2, is_active=True)
        start = date.today() + timedelta(days=10)
        booking = Booking.objects.create(apartment=prop, check_in=start, check_out=start + timedelta(days=5),
                                         total_price='100.00', status='CONFIRMED')
        self.assertTrue(CalendarBlock.objects.filter(property=prop).exists())
        booking.delete()
        self.assertFalse(CalendarBlock.objects.filter(property=prop).exists())


class PublicThrottleScopeTests(TestCase):
    def test_public_throttles_do_not_share_a_counter(self):
        from common.throttles import ContactRateThrottle, PublicBookingRateThrottle, PublicChatRateThrottle, PublicQuoteRateThrottle
        scopes = {cls.scope for cls in (ContactRateThrottle, PublicBookingRateThrottle, PublicChatRateThrottle, PublicQuoteRateThrottle)}
        self.assertEqual(len(scopes), 4)
        self.assertNotIn('anon', scopes)
