from django.test import TestCase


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
            **dates, 'guest_name': 'Prueba Reserva', 'guest_email': 'prueba@example.com',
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
            'property_id': self.prop.id, 'check_in': str(self.start),
            'check_out': str(self.start + timedelta(days=30)), 'guests': 2,
            'guest_name': 'Prueba Reserva', 'guest_email': 'prueba@example.com',
            'expected_total': '1.00',
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Booking.objects.exists())
