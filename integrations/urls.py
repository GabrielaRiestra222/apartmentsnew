from django.urls import path

from .stripe_checkout import stripe_webhook
from .views import cron_sync_ical, n8n_inbound, property_ical_export, public_booking, public_contact, public_quote

urlpatterns = [
    path('public-booking/', public_booking, name='public-booking'),
    path('public-quote/', public_quote, name='public-quote'),
    path('contact/', public_contact, name='public-contact'),
    path('properties/<int:pk>/ical/', property_ical_export, name='property-ical-export'),
    path('payments/stripe/webhook/', stripe_webhook, name='stripe-webhook'),
    path('system/sync-ical/', cron_sync_ical, name='cron-sync-ical'),
    path('integrations/n8n/inbound/', n8n_inbound, name='n8n-inbound'),
]
