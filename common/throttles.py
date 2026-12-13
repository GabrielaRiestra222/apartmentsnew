from rest_framework.throttling import AnonRateThrottle, UserRateThrottle

# Cada límite lleva su propio `scope`: si no, todos los AnonRateThrottle comparten el
# contador por IP ('anon') y, por ejemplo, diez presupuestos en la ficha bloqueaban
# después la reserva o el formulario de contacto de esa misma persona.


class ContactRateThrottle(AnonRateThrottle):
    scope = 'public_contact'
    rate = '20/hour'


class PublicBookingRateThrottle(AnonRateThrottle):
    scope = 'public_booking'
    rate = '20/hour'


class PublicChatRateThrottle(AnonRateThrottle):
    # Cada mensaje cuesta una llamada a la API de Anthropic.
    scope = 'public_chat'
    rate = '30/hour'


class AdminChatRateThrottle(UserRateThrottle):
    scope = 'admin_chat'
    rate = '60/hour'


class PublicQuoteRateThrottle(AnonRateThrottle):
    # Presupuestos de la ficha: se piden al cambiar fechas, así que el límite es más holgado.
    scope = 'public_quote'
    rate = '120/hour'
