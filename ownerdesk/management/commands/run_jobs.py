from datetime import timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from accounts.models import Profile, Role
from audit import core as audit
from audit.models import AuditEntry


class Command(BaseCommand):
    help = ('The regular housekeeping: tell teams about overdue in-house tickets, close attendance days people forgot to close, apply the idle '
            'rules. Run it every 10 minutes. With --daily it also emails the morning summary to the Owner(s) (run that once each morning).')

    def add_arguments(self, parser):
        parser.add_argument('--daily', action='store_true', help='Also send the daily summary to the Owner(s), once per day.')

    def handle(self, *args, daily=False, **options):
        now = timezone.now()
        from inhouse.services import escalate_overdue
        escalate_overdue()
        self.stdout.write('Checked overdue in-house tickets.')

        from hr import attrules, calc
        from hr.models import Attendance
        attrules.sweep_all(now)
        n = calc.close_stale(now)
        self.stdout.write(f'Closed {n} forgotten attendance day(s); idle rules applied.')

        from messaging import invytra, invytra_pull
        if invytra.configured():  # a safety net: the webhook is the fast way, this catches anything it missed
            try:
                r = invytra_pull.pull(None, force=True)
                self.stdout.write(f"Checked WhatsApp: {r['new']} new message(s).")
            except invytra.InvytraError as error:
                self.stdout.write(f'Could not ask WhatsApp: {error.message}')

        from messaging import whatsapp_retry
        stale = whatsapp_retry.give_up_stale()
        if stale:
            self.stdout.write(f'WhatsApp: {stale} message(s) that were waiting to retry marked not delivered.')

        from messaging import invytra_pull
        bad = invytra_pull.refresh_delivery()
        if bad:
            self.stdout.write(f'WhatsApp: {bad} message(s) found not delivered.')

        from messaging import template_sync
        n = template_sync.refresh_waiting(force=True)
        if n:
            self.stdout.write(f'WhatsApp templates: {n} approval(s) updated.')

        if daily:
            self.send_daily(now)

    def send_daily(self, now):
        from ownerdesk import summary
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        if AuditEntry.objects.filter(action='owner.daily.auto', at__gte=start).exists():
            self.stdout.write('Daily summary was already sent today.')
            return
        d = summary.daily(now)
        body = '\n'.join(d['lines']) + f'\n\nExceptions ({len(d["exceptions"])})\n' + ('\n'.join(f'- {e[1]} ({e[2]})' for e in d['exceptions'][:15]) or 'None')
        owners = list(Profile.objects.filter(role=Role.OWNER, status=Profile.Status.ACTIVE).values_list('email', flat=True))
        if not owners:
            self.stdout.write('No active Owner to send to.')
            return
        send_mail(f'Taxpolis daily summary · {now:%b %d}', body, settings.DEFAULT_FROM_EMAIL, owners, fail_silently=False)
        with transaction.atomic():
            audit.record(None, 'owner.daily.auto', 'Emailed the daily summary to the Owner(s)', f'{len(owners)} recipient(s)', label='System')
        self.stdout.write(f'Daily summary sent to {len(owners)} Owner(s).')
