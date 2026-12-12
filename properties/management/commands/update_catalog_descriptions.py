"""Apply reviewed copy atomically; refuse stale data and preserve a rollback manifest."""
import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from properties.models import Property


class Command(BaseCommand):
    help = 'Validate or apply reviewed property descriptions; dry-run unless --apply is given.'

    def add_arguments(self, parser):
        parser.add_argument('manifest')
        parser.add_argument('--apply', action='store_true')
        parser.add_argument('--rollback', action='store_true')

    def handle(self, *args, **options):
        changes = json.loads(Path(options['manifest']).read_text())
        identifiers = [change['id'] for change in changes]
        if len(set(identifiers)) != len(identifiers):
            raise CommandError('Duplicate property IDs in manifest.')
        with transaction.atomic():
            properties = {p.pk: p for p in Property.objects.select_for_update().filter(pk__in=identifiers)}
            for change in changes:
                prop = properties.get(change['id'])
                if prop is None or prop.title != change['title']:
                    raise CommandError(f"Property identity mismatch: {change['id']}")
                old, new = change['previous_description'], change['description']
                if options['rollback']:
                    old, new = new, old
                if prop.description == new:
                    continue
                if prop.description != old:
                    raise CommandError(f'Stale description for property {prop.pk}; no changes applied.')
                if options['apply']:
                    prop.description = new
                    prop.save(update_fields=['description'])
                self.stdout.write(f"{'Updated' if options['apply'] else 'Would update'} property {prop.pk}")
        self.stdout.write(self.style.SUCCESS('Applied.' if options['apply'] else 'Dry-run complete; no data changed.'))
