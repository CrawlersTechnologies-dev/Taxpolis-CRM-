import time

from django.core.management.base import BaseCommand

from messaging import invytra, invytra_pull


class Command(BaseCommand):
    help = ('Fetch new incoming WhatsApp messages from Invytra. Run once, or with --watch to keep checking every few seconds '
            '(use that on a laptop that has no public web address; on the server the webhook delivers messages instantly).')

    def add_arguments(self, parser):
        parser.add_argument('--watch', action='store_true', help='Keep running and check again and again until stopped (Ctrl+C).')
        parser.add_argument('--every', type=int, default=20, help='Seconds between checks with --watch (default 20).')

    def handle(self, *args, watch=False, every=20, **options):
        if not invytra.configured():
            self.stdout.write('WhatsApp is not connected (no INVYTRA_API_KEY). Nothing to fetch.')
            return
        while True:
            try:
                r = invytra_pull.pull(None, force=True)
                self.stdout.write(f"Checked {r['checked']} message(s): {r['new']} new ({r['unknown']} from unknown numbers).")
            except invytra.InvytraError as error:
                self.stdout.write(f'Could not ask Invytra: {error.message}')
            if not watch:
                return
            time.sleep(max(5, every))
