from rest_framework import serializers

from .models import ContentEntry

# Listas de tarjetas: clave -> campos obligatorios de cada tarjeta.
CARD_LISTS = {
    'journal.articles': {'category', 'title', 'excerpt', 'readTime', 'image'},
    'gastronomy.dishes': {'title', 'text', 'image'},
}


def validate_value(key, value):
    if key in CARD_LISTS:
        ok = isinstance(value, list) and all(
            isinstance(item, dict) and set(item) == CARD_LISTS[key]
            and all(isinstance(field, str) for field in item.values())
            for item in value
        )
        if not ok:
            raise serializers.ValidationError('Cada tarjeta debe tener todos sus campos rellenos con texto.')
        return value
    if isinstance(value, str) or (isinstance(value, list) and all(isinstance(item, str) for item in value)):
        return value
    raise serializers.ValidationError('El valor debe ser un texto o una lista de textos.')


class ContentEntrySerializer(serializers.ModelSerializer):
    class Meta:
        model = ContentEntry
        fields = ('id', 'language', 'key', 'value', 'updated_at')
        read_only_fields = ('id', 'language', 'key', 'updated_at')

    def validate(self, attrs):
        key = self.instance.key if self.instance else attrs.get('key')
        if 'value' in attrs:
            attrs['value'] = validate_value(key, attrs['value'])
        return attrs
