from rest_framework.throttling import AnonRateThrottle, UserRateThrottle


class ContactRateThrottle(AnonRateThrottle):
    rate = '10/hour'


class PublicBookingRateThrottle(AnonRateThrottle):
    rate = '10/hour'


class PublicChatRateThrottle(AnonRateThrottle):
    # Cada mensaje cuesta una llamada a la API de Anthropic.
    rate = '30/hour'


class AdminChatRateThrottle(UserRateThrottle):
    rate = '60/hour'


class PublicQuoteRateThrottle(AnonRateThrottle):
    # Presupuestos de la ficha: se piden al cambiar fechas, así que el límite es más holgado.
    rate = '120/hour'
