"""
Purge non-SRD monsters from the database.

Keeps the monsters of the bundled SRD 5.2.1 data (bestiary/srd_monsters.py), and deletes the others.
"""
from django.core.management.base import BaseCommand

from bestiary.models import Enemy
from bestiary.srd_monsters import RENAMED_MONSTERS, load_srd_monsters

# Older names count too, for a database that import_srd_monsters hasn't updated yet
SRD_MONSTER_NAMES = {monster['name'] for monster in load_srd_monsters()} | set(RENAMED_MONSTERS)


class Command(BaseCommand):
    help = 'Remove non-SRD monsters from the database (keeps only SRD 5.2.1 monsters)'

    def add_arguments(self, parser):
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Preview what would be deleted without actually deleting'
        )
        parser.add_argument(
            '--yes',
            action='store_true',
            help='Skip confirmation prompt'
        )

    def handle(self, *args, **options):
        dry_run = options['dry_run']
        skip_confirm = options['yes']

        # Normalize SRD names for case-insensitive comparison
        srd_names_lower = {name.lower() for name in SRD_MONSTER_NAMES}

        # Get all monsters in the database
        all_monsters = Enemy.objects.all().order_by('name')
        total_count = all_monsters.count()

        # Separate SRD vs non-SRD
        to_keep = []
        to_delete = []

        for monster in all_monsters:
            if monster.name.lower() in srd_names_lower:
                to_keep.append(monster)
            else:
                to_delete.append(monster)

        self.stdout.write(f'\nDatabase has {total_count} total monsters')
        self.stdout.write(f'SRD reference list has {len(SRD_MONSTER_NAMES)} monsters')
        self.stdout.write(self.style.SUCCESS(f'  ✅ SRD (keeping): {len(to_keep)}'))
        self.stdout.write(self.style.WARNING(f'  ❌ Non-SRD (deleting): {len(to_delete)}'))

        if to_delete:
            self.stdout.write('\nMonsters to be deleted:')
            for m in to_delete:
                self.stdout.write(f'  - {m.name} (CR {m.challenge_rating})')

        if dry_run:
            self.stdout.write(self.style.NOTICE('\n[DRY RUN] No changes made.'))
            return

        if not to_delete:
            self.stdout.write(self.style.SUCCESS('\nAll monsters are SRD-compliant! Nothing to delete.'))
            return

        if not skip_confirm:
            self.stdout.write(f'\nThis will permanently delete {len(to_delete)} monsters and all related data.')
            confirm = input('Are you sure? (yes/no): ')
            if confirm.lower() not in ('yes', 'y'):
                self.stdout.write('Aborted.')
                return

        # Delete non-SRD monsters (cascade deletes stats, attacks, etc.)
        deleted_count = 0
        for monster in to_delete:
            monster_name = monster.name
            monster.delete()
            deleted_count += 1
            self.stdout.write(f'  Deleted: {monster_name}')

        self.stdout.write(self.style.SUCCESS(
            f'\n✅ Purge complete! Deleted {deleted_count} non-SRD monsters. '
            f'{len(to_keep)} SRD monsters remain.'
        ))
