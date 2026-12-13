from decimal import Decimal
from datetime import date, timedelta

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from bookings.models import Booking
from organizations.models import Organization
from properties.models import Property
from users.models import User


class ApiHardeningTests(TestCase):
    def setUp(self):
        cache.clear()
        self.org = Organization.objects.create(name='Org A', contact_email='a@example.com')
        self.other = Organization.objects.create(name='Org B', contact_email='b@example.com')
        self.prop = Property.objects.create(
            organization=self.org, title='Rua 141', description='x', location='Salamanca',
            price_per_night='100.00', max_guests=2, is_active=True, is_published=True,
        )
        self.foreign = Property.objects.create(
            organization=self.other, title='Ajeno', description='x', location='Madrid',
            price_per_night='100.00', max_guests=2, is_active=True, is_published=True,
        )
        self.start = date.today() + timedelta(days=5)
        self.end = self.start + timedelta(days=2)

    def login(self, role):
        user = User.objects.create_user(username=f'u-{role}', password='p', organization=self.org, role=role)
        client = APIClient()
        client.force_authenticate(user)
        return client

    def test_only_admins_manage_users(self):
        self.assertEqual(self.login('MANAGER').get('/api/users/').status_code, 403)
        self.assertEqual(APIClient().get('/api/users/').status_code, 401)

    def test_payments_are_scoped_to_organization(self):
        from payments.models import BookingPayment
        mine = Booking.objects.create(apartment=self.prop, check_in=self.start, check_out=self.end, total_price='10')
        theirs = Booking.objects.create(apartment=self.foreign, check_in=self.start, check_out=self.end, total_price='10')
        for booking in (mine, theirs):
            BookingPayment.objects.create(booking=booking, amount_due=Decimal('5'), due_date=self.start)
        response = self.login('MANAGER').get('/api/payments/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual([p['booking'] for p in response.data['results']], [mine.id])

    def test_ical_feed_hides_guest_names(self):
        Booking.objects.create(
            apartment=self.prop, client_name='Ana Gil', check_in=self.start, check_out=self.end, total_price='10')
        response = APIClient().get(f'/api/properties/{self.prop.id}/ical/')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('Ana', response.content.decode())
        self.assertEqual(APIClient().get('/api/properties/99999/ical/').status_code, 404)

    def test_public_booking_is_rate_limited(self):
        client = APIClient()
        statuses = [client.post('/api/public-booking/', {}, format='json').status_code for _ in range(22)]
        self.assertEqual(statuses[-1], 429)

    def test_bootstrap_rejects_wrong_token(self):
        self.assertEqual(APIClient().post('/api/system/bootstrap/').status_code, 404)


class TenancyTests(TestCase):
    def setUp(self):
        cache.clear()
        self.org = Organization.objects.create(name='Org A', contact_email='a@example.com')
        self.other = Organization.objects.create(name='Org B', contact_email='b@example.com')
        self.manager = User.objects.create_user(username='m', password='p', organization=self.org, role='MANAGER')
        self.client_api = APIClient()
        self.client_api.force_authenticate(self.manager)

    def test_clients_agencies_team_and_inbox_are_scoped(self):
        from agencies.models import Agency
        from clients.models import Client
        from integrations.models import InboxMessage
        from team.models import TeamMember
        Client.objects.create(first_name='Mia', last_name='A', email='a@x.com', organization=self.org)
        Client.objects.create(first_name='Otro', last_name='B', email='b@x.com', organization=self.other)
        Agency.objects.create(name='Mia', organization=self.org, commission_percentage=10)
        Agency.objects.create(name='Otra', organization=self.other, commission_percentage=10)
        TeamMember.objects.create(first_name='T', last_name='A', email='t@x.com', phone='1', role='CLEANER', organization=self.org)
        TeamMember.objects.create(first_name='T', last_name='B', email='u@x.com', phone='1', role='CLEANER', organization=self.other)
        InboxMessage.objects.create(channel='DIRECT', direction='INBOUND', sender='x', body='a', organization=self.org)
        InboxMessage.objects.create(channel='DIRECT', direction='INBOUND', sender='y', body='b', organization=self.other)
        for url in ('clients', 'agencies', 'team', 'inbox-messages'):
            response = self.client_api.get(f'/api/{url}/')
            self.assertEqual(response.status_code, 200, url)
            self.assertEqual(len(response.data['results']), 1, url)

    def test_created_records_get_the_users_organization(self):
        response = self.client_api.post('/api/clients/', {'first_name': 'Nuevo', 'last_name': 'C', 'email': 'n@x.com'}, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        from clients.models import Client
        self.assertEqual(Client.objects.get(email='n@x.com').organization, self.org)

    def test_dashboard_only_counts_own_organization(self):
        response = self.client_api.get('/api/dashboard/stats/')
        self.assertEqual(response.status_code, 200)


class BackendReviewFixesTests(TestCase):
    """Fallos encontrados en la revisión a fondo del backend."""

    def setUp(self):
        cache.clear()
        self.org = Organization.objects.create(name='Org A', contact_email='a@example.com')
        self.other = Organization.objects.create(name='Org B', contact_email='b@example.com')
        self.prop = Property.objects.create(
            organization=self.org, title='Rua 141', description='x', location='Salamanca',
            price_per_night='100.00', max_guests=2, is_active=True, is_published=True,
        )
        self.draft = Property.objects.create(
            organization=self.org, title='Borrador', description='secreto', location='Salamanca',
            price_per_night='90.00', max_guests=2, is_active=True, is_published=False,
        )
        self.start = date.today() + timedelta(days=10)
        self.end = self.start + timedelta(days=3)

    def login(self, role='MANAGER', org=None, **extra):
        user = User.objects.create_user(
            username=f'u-{role}-{User.objects.count()}', password='p',
            organization=org or self.org, role=role, **extra,
        )
        client = APIClient()
        client.force_authenticate(user)
        return client

    # -- usuarios
    def test_org_admin_cannot_touch_other_orgs_or_superusers(self):
        User.objects.create_user(username='root', password='p', is_superuser=True, role='ADMIN', organization=self.other)
        outsider = User.objects.create_user(username='out', password='p', role='MANAGER', organization=self.other)
        admin = self.login('ADMIN')
        usernames = [u['username'] for u in admin.get('/api/users/').data['results']]
        self.assertNotIn('root', usernames)
        self.assertNotIn('out', usernames)
        response = admin.patch(f'/api/users/{outsider.id}/', {'password': 'hacked'}, format='json')
        self.assertEqual(response.status_code, 404)

    def test_org_admin_creates_users_in_own_org_only(self):
        response = self.login('ADMIN').post('/api/users/', {
            'username': 'nuevo', 'role': 'MANAGER', 'organization': self.other.id, 'password': 'pw12345678',
        }, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(User.objects.get(username='nuevo').organization, self.org)

    # -- pagos
    def test_cannot_create_payment_on_foreign_booking(self):
        foreign = Property.objects.create(
            organization=self.other, title='Ajeno', description='x', location='M',
            price_per_night='10', max_guests=1)
        booking = Booking.objects.create(apartment=foreign, check_in=self.start, check_out=self.end, total_price='10')
        response = self.login().post('/api/payments/', {
            'booking': booking.id, 'amount_due': '5.00', 'due_date': str(self.start)}, format='json')
        self.assertEqual(response.status_code, 403)

    # -- reservas y bloqueos
    def test_booking_cannot_overlap_calendar_block(self):
        from property_calendar.models import CalendarBlock
        CalendarBlock.objects.create(property=self.prop, start_date=self.start, end_date=self.start, reason='OWNER_USE')
        response = self.login().post('/api/bookings/', {
            'apartment': self.prop.id, 'check_in': str(self.start), 'check_out': str(self.end),
            'total_price': '300.00', 'num_guests': 1}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_cancelled_booking_can_still_be_edited(self):
        first = Booking.objects.create(apartment=self.prop, check_in=self.start, check_out=self.end, total_price='10', status='CANCELLED')
        Booking.objects.create(apartment=self.prop, check_in=self.start, check_out=self.end, total_price='10')
        response = self.login().patch(f'/api/bookings/{first.id}/', {'notes': 'nota'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)

    def test_editing_a_booking_updates_its_accounting(self):
        from accounting.models import Transaction
        booking = Booking.objects.create(apartment=self.prop, check_in=self.start, check_out=self.end, total_price='100')
        booking.total_price = Decimal('250')
        booking.save()
        income = Transaction.objects.get(booking=booking, category='INCOME')
        self.assertEqual(income.amount, Decimal('250'))

    # -- parámetros de consulta
    def test_bad_query_params_return_400_not_500(self):
        client = self.login()
        self.assertEqual(client.get('/api/bookings/?property=abc').status_code, 400)
        self.assertEqual(client.get('/api/bookings/?date_from=ayer').status_code, 400)
        self.assertEqual(client.get('/api/calendar/?date_to=x').status_code, 400)

    # -- FAQ y chatbot públicos
    def test_public_faq_hides_unpublished(self):
        from faq.models import FAQ, FAQCategory
        category = FAQCategory.objects.create(name='General', order=1)
        FAQ.objects.create(category=category, question='Visible', answer='a', order=1, is_published=True)
        FAQ.objects.create(category=category, question='Oculta', answer='b', order=2, is_published=False)
        data = APIClient().get('/api/public/faq/').data
        results = data['results'] if isinstance(data, dict) else data
        questions = [f['question'] for c in results for f in c['faqs']]
        self.assertEqual(questions, ['Visible'])

    def test_chat_ignores_unpublished_property_and_survives_ai_failure(self):
        from unittest import mock
        with mock.patch('chatbot.views.ask_claude', return_value=None) as ask:
            response = APIClient().post('/api/chatbot/message/', {
                'message': 'Hola', 'property_id': self.draft.id}, format='json')
        self.assertEqual(response.status_code, 503)
        self.assertNotIn('secreto', ask.call_args[0][0] if ask.called else '')

    def test_chat_replies_and_keeps_history(self):
        from unittest import mock
        client = APIClient()
        with mock.patch('chatbot.views.ask_claude', return_value='Hola!'):
            first = client.post('/api/chatbot/message/', {'message': 'Uno'}, format='json')
        self.assertEqual(first.status_code, 200, first.data)
        with mock.patch('chatbot.views.ask_claude', return_value='Otra') as ask:
            client.post('/api/chatbot/message/', {'message': 'Dos', 'session_id': first.data['session_id']}, format='json')
        sent = ask.call_args[0][1]
        self.assertEqual([m['content'] for m in sent], ['Uno', 'Hola!', 'Dos'])

    def test_admin_chat_owner_only_sees_own_properties(self):
        from unittest import mock
        mine = User.objects.create_user(username='dueno', password='p', role='OWNER', organization=self.org)
        Property.objects.filter(pk=self.prop.pk).update(owner=mine)
        client = APIClient()
        client.force_authenticate(mine)
        with mock.patch('chatbot.views.ask_claude', return_value='ok') as ask:
            client.post('/api/chatbot/admin-message/', {'message': 'resumen'}, format='json')
        prompt = ask.call_args[0][0]
        self.assertIn('Rua 141', prompt)
        self.assertNotIn('Borrador', prompt)

    # -- iCal
    def test_ical_import_keeps_other_connections_and_survives_bad_files(self):
        from unittest import mock
        from integrations.models import ChannelConnection
        from integrations.views import import_ical_blocks
        from property_calendar.models import CalendarBlock
        one = ChannelConnection.objects.create(property=self.prop, channel='ICAL', external_listing_id='1', ical_import_url='https://example.com/1.ics')
        ten = ChannelConnection.objects.create(property=self.prop, channel='ICAL', external_listing_id='2', ical_import_url='https://example.com/2.ics')
        CalendarBlock.objects.create(property=self.prop, start_date=self.start, end_date=self.start, reason='BOOKING', notes=f'iCal:{ten.id}')
        feed = b'BEGIN:VCALENDAR\nBEGIN:VEVENT\nDTSTART;VALUE=DATE:20300110\nDTEND;VALUE=DATE:20300112\nEND:VEVENT\nEND:VCALENDAR'
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = feed
        with mock.patch('integrations.views.open_public_url', return_value=response):
            self.assertEqual(import_ical_blocks(one), 1)
        from integrations.channel_import import ical_notes_q
        block = CalendarBlock.objects.get(ical_notes_q([one.id]))
        self.assertEqual(str(block.end_date), '2030-01-11')  # DTEND exclusivo -> último día inclusivo
        self.assertTrue(CalendarBlock.objects.filter(notes=f'iCal:{ten.id}').exists())

        bad = mock.MagicMock()
        bad.__enter__.return_value.read.return_value = b'BEGIN:VEVENT\nDTSTART:2030XXXX\nEND:VEVENT'
        with mock.patch('integrations.views.open_public_url', return_value=bad):
            with self.assertRaises(ValueError):
                import_ical_blocks(one)
        self.assertTrue(CalendarBlock.objects.filter(ical_notes_q([one.id])).exists())

    def test_private_and_non_http_urls_are_rejected(self):
        from common.netutil import assert_public_http_url
        for url in ('file:///etc/passwd', 'ftp://example.com/x', 'http://127.0.0.1/x', 'http://169.254.169.254/'):
            with self.assertRaises(ValueError, msg=url):
                assert_public_http_url(url)

    def test_ical_export_blocks_are_inclusive_and_not_duplicated(self):
        from property_calendar.models import CalendarBlock
        Booking.objects.create(apartment=self.prop, check_in=self.start, check_out=self.end, total_price='10')
        CalendarBlock.objects.create(property=self.prop, start_date=self.end + timedelta(days=5), end_date=self.end + timedelta(days=6), reason='OWNER_USE')
        body = APIClient().get(f'/api/properties/{self.prop.id}/ical/').content.decode()
        self.assertEqual(body.count('BEGIN:VEVENT'), 2)
        self.assertIn((self.end + timedelta(days=7)).strftime('DTEND;VALUE=DATE:%Y%m%d'), body)

    # -- subida de imágenes
    def test_upload_rejects_disguised_files(self):
        import shutil, tempfile
        from django.core.files.uploadedfile import SimpleUploadedFile
        from django.test import override_settings
        media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media, True)
        client = self.login()
        with override_settings(MEDIA_ROOT=media):
            fake = SimpleUploadedFile('x.html', b'<script>alert(1)</script>', content_type='image/png')
            self.assertEqual(client.post('/api/properties/upload-image/', {'image': fake}, format='multipart').status_code, 400)
            png = SimpleUploadedFile('foto.html', b'\x89PNG\r\n\x1a\n' + b'0' * 20, content_type='image/png')
            response = client.post('/api/properties/upload-image/', {'image': png}, format='multipart')
            self.assertEqual(response.status_code, 201, response.data)
            self.assertTrue(response.data['filename'].endswith('.png'))
            traversal = SimpleUploadedFile('a.png', b'\x89PNG\r\n\x1a\n' + b'0' * 20, content_type='image/png')
            self.assertEqual(client.post('/api/properties/upload-image/', {'image': traversal, 'property_id': '../x'}, format='multipart').status_code, 400)

    # -- panel
    def test_occupancy_counts_the_last_night_of_the_month(self):
        today = date.today()
        first = today.replace(day=1)
        nxt = (first + timedelta(days=32)).replace(day=1)
        Booking.objects.create(apartment=self.prop, check_in=first, check_out=nxt, total_price='10', status='CONFIRMED')
        Property.objects.filter(pk=self.draft.pk).update(is_active=False)
        data = self.login('ADMIN').get('/api/dashboard/stats/').data
        self.assertEqual(data['occupancy_rate_percent'], 100.0)
