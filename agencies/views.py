from rest_framework import viewsets
from common.permissions import OwnerScopedQuerysetMixin
from common.permissions import IsStaffRole
from .models import Agency
from .serializers import AgencySerializer


class AgencyViewSet(OwnerScopedQuerysetMixin, viewsets.ModelViewSet):
    queryset = Agency.objects.all().order_by('name')
    serializer_class = AgencySerializer
    permission_classes = [IsStaffRole]
    organization_lookup = 'organization'
    assign_organization = True
