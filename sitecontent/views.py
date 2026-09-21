from django.db import transaction
from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from common.permissions import IsStaffRole

from .defaults import ensure_seeded
from .models import ContentEntry
from .serializers import ContentEntrySerializer, validate_value


class SiteContentViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.UpdateModelMixin, viewsets.GenericViewSet):
    """Textos de la landing pública. Solo ADMIN y MANAGER."""

    queryset = ContentEntry.objects.all()
    serializer_class = ContentEntrySerializer
    permission_classes = [IsStaffRole]
    pagination_class = None
    http_method_names = ['get', 'patch', 'post', 'head', 'options']

    def list(self, request, *args, **kwargs):
        ensure_seeded()
        return super().list(request, *args, **kwargs)

    @action(detail=False, methods=['post'])
    def bulk(self, request):
        """Guarda varios textos de una vez: {"entries": [{"language", "key", "value"}]}."""
        entries = request.data.get('entries', [])
        with transaction.atomic():
            saved = []
            for item in entries:
                entry = ContentEntry.objects.filter(language=item.get('language'), key=item.get('key')).first()
                if entry is None:
                    continue
                entry.value = validate_value(entry.key, item.get('value'))
                entry.save()
                saved.append(entry)
        return Response(ContentEntrySerializer(saved, many=True).data)


class PublicSiteContentView(APIView):
    """Textos editados, por idioma, para que la landing los combine con los suyos."""

    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        content = {'es': {}, 'en': {}}
        for entry in ContentEntry.objects.all():
            content.setdefault(entry.language, {})[entry.key] = entry.value
        return Response(content)
