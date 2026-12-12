from datetime import timedelta

import anthropic
from django.conf import settings
from django.utils import timezone
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework import status

CHAT_UNAVAILABLE = 'El asistente no está disponible ahora mismo. Inténtalo de nuevo en unos minutos.'


def ask_claude(system_prompt, messages, max_tokens):
    """Llama al modelo. Devuelve el texto, o None si el servicio falla."""
    try:
        client = anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY)
        response = client.messages.create(
            model='claude-haiku-4-5-20251001',
            max_tokens=max_tokens,
            system=system_prompt,
            messages=messages,
        )
        return response.content[0].text
    except (anthropic.APIError, IndexError):
        return None

from .models import ChatSession
from .serializers import AdminChatMessageInputSerializer, ChatMessageInputSerializer
from common.tenancy import default_organization
from common.permissions import sees_all_organizations
from common.throttles import AdminChatRateThrottle, PublicChatRateThrottle
from faq.models import FAQ
from integrations.models import InboxMessage
from properties.models import Property
from bookings.models import Booking


SITE_URL = 'https://apartments-landing.vercel.app'


def _money(value):
    return f"{value:.0f} €" if value not in (None, '') else ''


def describe_property_for_guest(prop, today):
    """Ficha en texto para el asistente: solo datos públicos y la ocupación futura."""
    eq = prop.equipment or {}
    monthly = [
        ('15 días', eq.get('price_15_days')), ('1 mes', eq.get('price_1_month')),
        ('2 meses', eq.get('price_2_months')), ('3-5 meses', eq.get('price_3_5_months')),
        ('6+ meses', eq.get('price_6_months')),
    ]
    monthly = ', '.join(f"{label}: {value[0] if isinstance(value, list) else value} €"
                        for label, value in monthly if value and (value[0] if isinstance(value, list) else value))
    amenities = ', '.join(
        item for key in ('kitchen', 'bathroom', 'other', 'outdoor', 'multimedia')
        for item in (eq.get(key) or []) if isinstance(item, str)
    )
    busy = Booking.objects.filter(apartment=prop, check_out__gte=today).exclude(status='CANCELLED').order_by('check_in')
    busy_text = '; '.join(f"{b.check_in:%d/%m/%Y}-{b.check_out:%d/%m/%Y}" for b in busy[:8]) or 'sin reservas futuras'
    lines = [
        f"- {prop.title} (id {prop.pk}). Ficha: {SITE_URL}/apartments/{prop.pk}",
        f"  {prop.description or prop.location}",
        f"  Dirección: {prop.address}. Hasta {prop.max_guests} huéspedes, {prop.rooms} dormitorio(s), {prop.bathrooms} baño(s)"
        + (f", {prop.size_m2} m2" if getattr(prop, 'size_m2', None) else '') + '.',
        f"  Precio base {_money(prop.price_per_night)}/noche; limpieza {_money(prop.cleaning_fee)}."
        + (f" Estancia mínima {prop.min_nights} noches." if prop.min_nights else ''),
    ]
    if monthly:
        lines.append(f"  Tarifas por estancia: {monthly}.")
    if amenities:
        lines.append(f"  Equipamiento: {amenities}.")
    if prop.rules:
        lines.append('  Normas: ' + ' '.join(prop.rules.split()))
    lines.append(f"  Fechas ocupadas: {busy_text}.")
    return '\n'.join(lines)


class ChatbotMessageView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [PublicChatRateThrottle]

    def post(self, request):
        serializer = ChatMessageInputSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        data = serializer.validated_data
        user_message = data['message']
        property_id = data.get('property_id')
        session_id = data.get('session_id')

        # Solo se habla de propiedades publicadas; un id inventado se ignora.
        public_property = (
            Property.objects.filter(pk=property_id, is_published=True, is_active=True).first()
            if property_id else None
        )
        property_id = public_property.pk if public_property else None

        if session_id:
            session, _ = ChatSession.objects.get_or_create(
                session_id=session_id,
                defaults={'property_id': property_id},
            )
        else:
            session = ChatSession.objects.create(property_id=property_id)

        organization_id = (
            public_property.organization_id if public_property else None
        ) or getattr(default_organization(), 'id', None)

        InboxMessage.objects.create(
            organization_id=organization_id,
            channel='DIRECT',
            direction='INBOUND',
            sender=str(session.session_id),
            recipient='web',
            body=user_message,
            external_id=f'chat-{session.session_id}-{len(session.messages)}-in',
        )

        today = timezone.localdate()
        catalog = Property.objects.filter(is_published=True, is_active=True).order_by('title')
        property_info = '\n'.join(describe_property_for_guest(p, today) for p in catalog)
        if public_property:
            property_info = (
                f"El huésped está viendo ahora: {public_property.title} (id {public_property.pk}).\n\n"
                + property_info
            )

        faqs = FAQ.objects.filter(is_published=True).select_related('category').order_by('order')
        faq_list = '\n'.join(
            f"Q: {faq.question}\nA: {faq.answer}" for faq in faqs
        )

        system_prompt = (
            "You are the concierge of Apartments in Salamanca: tourist and mid-stay (temporada) apartments "
            "in the historic centre of Salamanca, on Rúa Mayor and calle San Pablo, a few minutes' walk from "
            "the Plaza Mayor, the Cathedrals and the University. You chat with prospective or current guests "
            "through a plain-text widget on the website. Be warm and polished, like a boutique hotel concierge.\n"
            "Your goal is to help the guest choose the right apartment and book it. When the guest gives dates "
            "and number of guests, recommend the apartments that fit (capacity, minimum stay, not overlapping "
            "the occupied dates listed) and give the link to their page, where they can request the booking. "
            "Use the stay tariffs (15 days, 1 month...) for longer stays. Today is "
            f"{timezone.localdate():%d/%m/%Y}.\n"
            "Answer questions about properties, availability, check-in, rules, the neighbourhood and Salamanca.\n"
            "Always answer in the same language the user writes in.\n"
            "Never invent prices or dates not provided below.\n"
            "If unsure, suggest contacting the host directly — but only as a last resort, not the default answer.\n\n"
            "FORMATTING: reply in plain conversational text only. Never use markdown — no headings (#), "
            "no bold (**), no bullet points or numbered lists, no emoji as list markers. Write like a "
            "normal chat message: short paragraphs, 2-4 sentences unless the user clearly wants more detail. "
            "If you list a few options, do it inline in a sentence, not as a list.\n\n"
            "If no specific property is selected, still answer general questions (e.g. 'do you allow pets?') "
            "as best you can using the info below across all properties, instead of asking the guest to pick "
            "one first — only ask for a property if the answer genuinely differs per property and you need "
            "to know which one.\n\n"
            f"PROPERTIES INFO:\n{property_info or 'No specific property selected.'}\n\n"
            f"FREQUENTLY ASKED QUESTIONS:\n{faq_list or 'No FAQs available.'}"
        )

        # La conversación anterior da contexto a la respuesta.
        history = [{'role': turn['role'], 'content': turn['content']} for turn in session.messages[-10:]]
        reply = ask_claude(system_prompt, history + [{'role': 'user', 'content': user_message}], max_tokens=500)
        if reply is None:
            return Response({'detail': CHAT_UNAVAILABLE}, status=status.HTTP_503_SERVICE_UNAVAILABLE)

        InboxMessage.objects.create(
            organization_id=organization_id,
            channel='DIRECT',
            direction='OUTBOUND',
            sender='assistant',
            recipient=str(session.session_id),
            body=reply,
            external_id=f'chat-{session.session_id}-{len(session.messages)}-out',
            is_read=True,
        )

        messages = list(session.messages)
        messages.append({'role': 'user', 'content': user_message})
        messages.append({'role': 'assistant', 'content': reply})
        session.messages = messages[-50:]
        session.save(update_fields=['messages'])

        return Response({
            'reply': reply,
            'session_id': str(session.session_id),
        })


class AdminChatbotMessageView(APIView):
    """Internal assistant for CRM staff — has access to real bookings/properties."""

    permission_classes = [IsAuthenticated]
    throttle_classes = [AdminChatRateThrottle]

    def post(self, request):
        serializer = AdminChatMessageInputSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        data = serializer.validated_data
        user_message = data['message']
        history = data.get('history', [])

        user = request.user
        org = user.organization
        properties_qs = Property.objects.all()
        bookings_qs = Booking.objects.all()
        if not sees_all_organizations(user):
            properties_qs = properties_qs.filter(organization=org)
            bookings_qs = bookings_qs.filter(apartment__organization=org)
        if user.role == 'OWNER' and not user.is_superuser:
            properties_qs = properties_qs.filter(owner=user)
            bookings_qs = bookings_qs.filter(apartment__owner=user)
        properties = properties_qs.order_by('title')

        today = timezone.localdate()
        upcoming_cutoff = today + timedelta(days=90)
        bookings = (
            bookings_qs
            .filter(check_out__gte=today - timedelta(days=30), check_in__lte=upcoming_cutoff)
            .select_related('apartment', 'client')
            .order_by('check_in')[:50]
        )

        properties_info = '\n'.join(
            describe_property_for_guest(prop, today)
            + f"\n  Estado interno: {'publicada' if prop.is_published else 'borrador'}, {'activa' if prop.is_active else 'inactiva'}."
            for prop in properties
        ) or 'No hay propiedades registradas.'

        bookings_info = '\n'.join(
            f"- Reserva #{b.id} | {b.apartment.title} | "
            f"{b.client_name or (b.client.first_name + ' ' + b.client.last_name if b.client else 'sin cliente')} | "
            f"{b.check_in} → {b.check_out} | estado: {b.status} | "
            f"total: {b.total_price}€ | pagado: {b.total_paid}€ | pendiente: {b.remaining_balance}€"
            for b in bookings
        ) or 'No hay reservas en los últimos 30 días ni próximos 90 días.'

        system_prompt = (
            "You are the internal assistant for the staff of a vacation rental management company, "
            "used inside their private admin CRM. You are talking to a staff member, not a guest — "
            "you DO have access to their real booking and property data below, so use it directly "
            "instead of telling them to contact support or log into an admin panel (they already are).\n"
            "Always answer in the same language the user writes in. Be concise and concrete. "
            "Never invent bookings, prices or availability not listed below.\n"
            "Reply in plain conversational text, no markdown headings or bold — a short inline list "
            "separated by commas or line breaks is fine, but avoid heavy formatting.\n\n"
            f"ORGANIZATION: {org.name if org else 'all organizations (staff has no org assigned)'}\n\n"
            f"PROPERTIES:\n{properties_info}\n\n"
            f"BOOKINGS (last 30 days + next 90 days):\n{bookings_info}"
        )

        messages = [{'role': turn['role'], 'content': turn['content']} for turn in history]
        messages.append({'role': 'user', 'content': user_message})

        reply = ask_claude(system_prompt, messages, max_tokens=700)
        if reply is None:
            return Response({'detail': CHAT_UNAVAILABLE}, status=status.HTTP_503_SERVICE_UNAVAILABLE)

        return Response({'reply': reply})


# Alias so both import names work
ChatbotView = ChatbotMessageView
