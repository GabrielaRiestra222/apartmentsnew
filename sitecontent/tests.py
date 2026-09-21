from django.contrib.auth import get_user_model
from rest_framework.test import APITestCase

from .models import ContentEntry

User = get_user_model()


class SiteContentTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_user('admin1', password='x', role='ADMIN', is_superuser=True)
        self.owner = User.objects.create_user('owner1', password='x', role='OWNER')

    def test_public_endpoint_is_anonymous_and_starts_empty(self):
        response = self.client.get('/api/public/site-content/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, {'es': {}, 'en': {}})

    def test_owner_cannot_read_or_edit(self):
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.get('/api/site-content/').status_code, 403)

    def test_listing_seeds_the_original_texts_once(self):
        self.client.force_authenticate(self.admin)
        first = self.client.get('/api/site-content/')
        self.assertEqual(first.status_code, 200)
        total = len(first.data)
        self.assertGreater(total, 100)
        self.assertTrue(any(e['key'] == 'hero.kicker' and e['language'] == 'en' for e in first.data))
        self.assertEqual(len(self.client.get('/api/site-content/').data), total)

    def test_edit_is_published_and_not_overwritten_by_reseeding(self):
        self.client.force_authenticate(self.admin)
        entries = self.client.get('/api/site-content/').data
        hero = next(e for e in entries if e['language'] == 'es' and e['key'] == 'hero.kicker')

        response = self.client.patch(f"/api/site-content/{hero['id']}/", {'value': 'Salamanca, ciudad viva'}, format='json')
        self.assertEqual(response.status_code, 200)

        self.client.get('/api/site-content/')
        self.client.force_authenticate(None)
        public = self.client.get('/api/public/site-content/').data
        self.assertEqual(public['es']['hero.kicker'], 'Salamanca, ciudad viva')

    def test_key_and_language_cannot_be_changed(self):
        self.client.force_authenticate(self.admin)
        entry = self.client.get('/api/site-content/').data[0]
        self.client.patch(f"/api/site-content/{entry['id']}/", {'key': 'otra', 'language': 'en', 'value': 'v'}, format='json')
        stored = ContentEntry.objects.get(pk=entry['id'])
        self.assertEqual((stored.key, stored.language), (entry['key'], entry['language']))

    def test_rejects_invalid_values(self):
        self.client.force_authenticate(self.admin)
        entries = self.client.get('/api/site-content/').data
        hero = next(e for e in entries if e['key'] == 'hero.kicker')
        self.assertEqual(self.client.patch(f"/api/site-content/{hero['id']}/", {'value': {'a': 1}}, format='json').status_code, 400)
        articles = next(e for e in entries if e['key'] == 'journal.articles')
        self.assertEqual(self.client.patch(f"/api/site-content/{articles['id']}/", {'value': [{'title': 'solo'}]}, format='json').status_code, 400)

    def test_bulk_saves_several_entries(self):
        self.client.force_authenticate(self.admin)
        self.client.get('/api/site-content/')
        response = self.client.post('/api/site-content/bulk/', {'entries': [
            {'language': 'es', 'key': 'hero.kicker', 'value': 'A'},
            {'language': 'en', 'key': 'hero.kicker', 'value': 'B'},
        ]}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(ContentEntry.objects.get(language='en', key='hero.kicker').value, 'B')
