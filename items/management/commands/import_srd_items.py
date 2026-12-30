"""Puts the official SRD 5.2.1 equipment and magic items in the database, from the data bundled with this app."""
from django.apps import apps
from django.core.management.base import BaseCommand
from django.db import transaction

from items.srd_items import update_srd_items


class Command(BaseCommand):
    help = 'Add the official SRD 5.2.1 equipment and magic items, and update the ones already there'

    def handle(self, *args, **options):
        with transaction.atomic():
            updated, added = update_srd_items(apps.get_model)
        self.stdout.write(self.style.SUCCESS(f'SRD 5.2.1 items: {updated} updated, {added} added.'))
