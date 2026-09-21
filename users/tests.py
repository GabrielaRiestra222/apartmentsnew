from django.contrib.auth import get_user_model
from rest_framework.test import APITestCase

User = get_user_model()


class PasswordChangeTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_user('boss', password='x', role='ADMIN', is_superuser=True)
        self.owner = User.objects.create_user('duena', password='vieja-123', role='OWNER')

    def login(self, username, password):
        return self.client.post('/api/token/', {'username': username, 'password': password}, format='json')

    def test_admin_can_set_another_users_password(self):
        self.client.force_authenticate(self.admin)
        response = self.client.patch(f'/api/users/{self.owner.id}/', {'password': 'nueva-Clave-9'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('password', response.data)

        self.client.force_authenticate(None)
        self.assertEqual(self.login('duena', 'nueva-Clave-9').status_code, 200)
        self.assertEqual(self.login('duena', 'vieja-123').status_code, 401)

    def test_owner_cannot_change_someone_elses_password(self):
        self.client.force_authenticate(self.owner)
        response = self.client.patch(f'/api/users/{self.admin.id}/', {'password': 'hackeada-99'}, format='json')
        self.assertIn(response.status_code, (403, 404))
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.check_password('x'))
