from django.core.management.base import BaseCommand, CommandError

from seeding.core import DEMO_DOMAIN, has_demo_data, seed, wipe


class Command(BaseCommand):
    help = (f'Fill the database with sample data (staff, leads, tasks). Every row is marked with an '
            f'@{DEMO_DOMAIN} address, so --wipe removes only the sample data and never anything real.')

    def add_arguments(self, parser):
        parser.add_argument('--wipe', action='store_true', help='Remove the sample data and stop.')
        parser.add_argument('--leads', type=int, default=120, help='How many sample leads to make (default 120).')

    def handle(self, *args, wipe_only=False, **options):
        if options['wipe']:
            for what, n in wipe().items():
                self.stdout.write(f'{n:>5}  {what}')
            self.stdout.write(self.style.SUCCESS('Sample data removed. Real data was not touched.'))
            return
        if has_demo_data():
            raise CommandError('Sample data is already there. Run it with --wipe first if you want a fresh set.')
        if not 1 <= options['leads'] <= 2000:
            raise CommandError('--leads must be between 1 and 2000.')
        for what, n in seed(options['leads']).items():
            self.stdout.write(f'{n:>5}  {what}')
        self.stdout.write(self.style.SUCCESS('Sample data added. Remove it any time with: manage.py seed_demo --wipe'))
