from django.utils import timezone
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from common.permissions import OwnerScopedQuerysetMixin
from common.query import date_param, int_param
from .models import Booking
from .serializers import BookingSerializer


class BookingPagination(PageNumberPagination):
    page_size = 100
    page_size_query_param = 'page_size'
    max_page_size = 1000


class BookingViewSet(OwnerScopedQuerysetMixin, viewsets.ModelViewSet):
    queryset = (
        Booking.objects
        .select_related('apartment', 'client', 'agency')
        .prefetch_related('payments', 'apartment__images')
        .order_by('-check_in')
    )
    serializer_class = BookingSerializer
    permission_classes = [IsAuthenticated]
    organization_lookup = 'apartment__organization'
    owner_lookup = 'apartment__owner'
    pagination_class = BookingPagination

    def get_queryset(self):
        queryset = super().get_queryset()
        property_id = int_param(self.request, 'property', 'apartment')
        date_from = date_param(self.request, 'date_from', 'start')
        date_to = date_param(self.request, 'date_to', 'end')
        if property_id:
            queryset = queryset.filter(apartment_id=property_id)
        if date_from:
            queryset = queryset.filter(check_out__gte=date_from)
        if date_to:
            queryset = queryset.filter(check_in__lte=date_to)
        return queryset

    @action(detail=True, methods=['post'], url_path='return-deposit')
    def return_deposit(self, request, pk=None):
        """Mark this booking's security deposit as returned to the guest."""
        booking = self.get_object()
        booking.deposit_returned = True
        booking.deposit_returned_at = timezone.now()
        booking.save(update_fields=['deposit_returned', 'deposit_returned_at'])
        return Response(self.get_serializer(booking).data)
