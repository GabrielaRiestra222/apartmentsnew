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
