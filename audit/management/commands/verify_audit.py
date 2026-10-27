from django.core.management.base import BaseCommand, CommandError

from audit import core


class Command(BaseCommand):
    help = 'Check that no audit log entry has been changed or removed.'

    def handle(self, *args, **options):
        ok, checked, bad = core.verify()
        if not ok:
            where = f'at entry {bad}' if bad else 'at the end (newest entries are missing)'
            raise CommandError(f'The audit log does NOT match its fingerprints {where} after {checked} good entries.')
        self.stdout.write(self.style.SUCCESS(f'Audit log is intact: {checked} entries checked.'))
