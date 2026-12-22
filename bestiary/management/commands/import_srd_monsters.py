"""Puts the official SRD 5.2.1 monsters in the database, from the data bundled with this app."""
from django.apps import apps
from django.core.management.base import BaseCommand
from django.db import transaction

from bestiary.srd_monsters import load_srd_monsters, update_srd_monsters


class Command(BaseCommand):
    help = 'Add the official SRD 5.2.1 monsters, and update the ones already there'

    def add_arguments(self, parser):
        parser.add_argument('--limit', type=int, default=None, help='Limit number of monsters to import')
        parser.add_argument('--search', type=str, default=None, help='Only monsters with this in their name')

    def handle(self, *args, **options):
        monsters = load_srd_monsters()
        if options['search']:
            monsters = [m for m in monsters if options['search'].lower() in m['name'].lower()]
        monsters = monsters[:options['limit']]
        with transaction.atomic():
            updated, added = update_srd_monsters(lambda name: apps.get_model('bestiary', name), monsters=monsters)
        self.stdout.write(self.style.SUCCESS(f'SRD 5.2.1 monsters: {updated} updated, {added} added.'))
