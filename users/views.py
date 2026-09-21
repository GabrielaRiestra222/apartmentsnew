from rest_framework import viewsets

from common.permissions import IsAdminRole, sees_all_organizations
from .models import User
from .serializers import UserSerializer


class UserViewSet(viewsets.ModelViewSet):
    """Gestión de cuentas y roles, reservada a administradores."""

    queryset = User.objects.all().order_by('username')
    serializer_class = UserSerializer
    permission_classes = [IsAdminRole]

    def get_queryset(self):
        queryset = super().get_queryset()
        user = self.request.user
        if sees_all_organizations(user):
            return queryset
        # Un admin de organización solo gestiona cuentas de la suya, nunca superusuarios.
        return queryset.filter(organization_id=user.organization_id, is_superuser=False)

    def perform_create(self, serializer):
        user = self.request.user
        if sees_all_organizations(user):
            serializer.save()
        else:
            serializer.save(organization=user.organization)

    def perform_update(self, serializer):
        user = self.request.user
        if sees_all_organizations(user):
            serializer.save()
        else:
            serializer.save(organization=user.organization)
