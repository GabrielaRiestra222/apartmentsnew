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
