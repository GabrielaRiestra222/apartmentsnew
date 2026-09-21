import hmac
import calendar as cal
import os
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Sum
from django.utils import timezone
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounting.models import Transaction
from common.permissions import sees_all_organizations
from bookings.models import Booking
from cleaning.models import CleaningTask
from maintenance.models import MaintenanceRequest
from properties.models import Property


class DashboardStatsView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        today = timezone.localdate()
        current_month = today.month
        current_year = today.year
        days_in_month = cal.monthrange(current_year, current_month)[1]
        month_start = date(current_year, current_month, 1)
        # Fin exclusivo: el check-out de una reserva es el día en que ya no se pernocta.
        month_end = date(current_year, current_month, days_in_month) + timedelta(days=1)

        is_owner = bool(
            request.user
            and request.user.is_authenticated
            and not request.user.is_superuser
            and getattr(request.user, 'role', None) == 'OWNER'
        )

        transactions = Transaction.objects.filter(is_void=False)
        bookings = Booking.objects.all()
        cleaning_tasks = CleaningTask.objects.all()
        maintenance_requests = MaintenanceRequest.objects.all()
        properties = Property.objects.all()

        user = request.user
        if not sees_all_organizations(user):
            org = user.organization_id
            transactions = transactions.filter(property__organization_id=org)
            bookings = bookings.filter(apartment__organization_id=org)
            cleaning_tasks = cleaning_tasks.filter(property__organization_id=org)
            maintenance_requests = maintenance_requests.filter(property__organization_id=org)
            properties = properties.filter(organization_id=org)

        if is_owner:
            transactions = transactions.filter(property__owner=request.user)
            bookings = bookings.filter(apartment__owner=request.user)
            cleaning_tasks = cleaning_tasks.filter(property__owner=request.user)
            maintenance_requests = maintenance_requests.filter(property__owner=request.user)
            properties = properties.filter(owner=request.user)

        # Revenue from accounting Transactions (INCOME category)
        revenue_month = (
            transactions
            .filter(category='INCOME', date__year=current_year, date__month=current_month)
            .aggregate(total=Sum('amount'))['total'] or Decimal('0.00')
        )
        revenue_year = (
            transactions
            .filter(category='INCOME', date__year=current_year)
            .aggregate(total=Sum('amount'))['total'] or Decimal('0.00')
        )

        # Active bookings: confirmed and not yet checked out
        active_bookings = bookings.filter(
            status='CONFIRMED',
            check_out__gte=today,
        ).count()

        # Today's check-ins / check-outs
        pending_checkins_today = bookings.filter(
            status='CONFIRMED',
            check_in=today,
        ).count()
        pending_checkouts_today = bookings.filter(
            status='CONFIRMED',
            check_out=today,
        ).count()

        # Pending payments: sum of remaining_balance for CONFIRMED bookings
        confirmed_bookings = bookings.filter(status='CONFIRMED').prefetch_related('payments')
        pending_payments = sum(b.remaining_balance for b in confirmed_bookings)

        # Pending cleanings
        pending_cleanings = cleaning_tasks.filter(
            status__in=['PENDING', 'IN_PROGRESS']
        ).count()

        # Open maintenance
        open_maintenance = maintenance_requests.filter(
            status__in=['OPEN', 'IN_PROGRESS']
        ).count()

        # Occupancy rate: booked days this month / (total days this month × active properties)
        total_active = properties.filter(is_active=True).count()
        bookings_this_month = bookings.filter(
            status='CONFIRMED',
            check_in__lt=month_end,
            check_out__gt=month_start,
        )
        total_booked_days = 0
        for booking in bookings_this_month:
            overlap_start = max(booking.check_in, month_start)
            overlap_end = min(booking.check_out, month_end)
            days = (overlap_end - overlap_start).days
            if days > 0:
                total_booked_days += days

        total_possible_days = days_in_month * total_active
        occupancy_rate = (
            round((total_booked_days / total_possible_days) * 100, 1)
            if total_possible_days else 0.0
        )

        return Response({
            'total_revenue_month': revenue_month,
            'total_revenue_year': revenue_year,
            'active_bookings': active_bookings,
            'pending_checkins_today': pending_checkins_today,
            'pending_checkouts_today': pending_checkouts_today,
            'pending_payments': pending_payments,
            'pending_cleanings': pending_cleanings,
            'open_maintenance': open_maintenance,
            'occupancy_rate_percent': occupancy_rate,
        })


class SystemBootstrapView(APIView):
    """
    Runs pending migrations and syncs the default admin account against
    whatever database is configured (Postgres in production). There is no
    shell access on Vercel's serverless runtime, so this is the only way to
    apply migrations after a deploy — it only runs when the caller presents
    BOOTSTRAP_TOKEN via the X-Bootstrap-Token header, and does nothing if
    that env var isn't set (so it's inert until deliberately configured).
    """
    permission_classes = [AllowAny]

    def post(self, request):
        expected_token = os.environ.get('BOOTSTRAP_TOKEN')
        provided_token = request.headers.get('X-Bootstrap-Token')

        if not expected_token or not hmac.compare_digest(provided_token or '', expected_token):
            return Response({'detail': 'Not found.'}, status=404)

        from common.bootstrap import run_migrations_and_sync_admin

        run_migrations_and_sync_admin()
        return Response({'status': 'ok'})
