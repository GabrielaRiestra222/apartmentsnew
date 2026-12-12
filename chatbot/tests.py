from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient

from organizations.models import Organization
from properties.models import Property
from users.models import User


class AdminCatalogContextTests(TestCase):
    @patch('chatbot.views.ask_claude', return_value='Respuesta de prueba')
    def test_staff_gets_stay_rates_without_other_organizations(self, ask):
        org = Organization.objects.create(name='Own organization')
        foreign = Organization.objects.create(name='Foreign organization')
        user = User.objects.create_user(username='manager', password='test-only', role='MANAGER', organization=org)
        Property.objects.create(title='Own apartment', organization=org, price_per_night=50,
                                max_guests=2, equipment={'price_1_month': ['1200']})
        Property.objects.create(title='Foreign apartment', organization=foreign, price_per_night=99, max_guests=2)
        client = APIClient()
        client.force_authenticate(user)
        response = client.post('/api/chatbot/admin-message/', {'message': 'Tarifas', 'history': []}, format='json')
        self.assertEqual(response.status_code, 200)
        prompt = ask.call_args.args[0]
        self.assertIn('Own apartment', prompt)
        self.assertIn('1200', prompt)
        self.assertNotIn('Foreign apartment', prompt)
