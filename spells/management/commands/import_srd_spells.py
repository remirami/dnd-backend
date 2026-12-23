"""Puts the official SRD 5.2.1 spells in the database, from the data bundled with this app."""
from django.apps import apps
from django.core.management.base import BaseCommand
from django.db import transaction

from spells.srd_spells import update_srd_spells


class Command(BaseCommand):
    help = 'Add the official SRD 5.2.1 spells, and update the ones already there'

    def handle(self, *args, **options):
        with transaction.atomic():
            updated, added = update_srd_spells(apps.get_model)
        self.stdout.write(self.style.SUCCESS(f'SRD 5.2.1 spells: {updated} updated, {added} added.'))
