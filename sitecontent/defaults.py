import json
from pathlib import Path

from .models import ContentEntry


def load_defaults():
    with open(Path(__file__).with_name('defaults.json'), encoding='utf-8') as handle:
        return json.load(handle)


def ensure_seeded():
    """Crea los textos que falten con el contenido original de la landing.

    Nunca pisa lo que ya se haya editado, así que es seguro llamarlo siempre.
    """
    existing = set(ContentEntry.objects.values_list('language', 'key'))
    missing = [
        ContentEntry(language=language, key=key, value=value)
        for language, entries in load_defaults().items()
        for key, value in entries.items()
        if (language, key) not in existing
    ]
    if missing:
        ContentEntry.objects.bulk_create(missing, ignore_conflicts=True)
