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

        from hr import attrules
        from hr.models import Attendance
        attrules.sweep_all(now)
        stale = Attendance.objects.filter(clock_out__isnull=True, clock_in__lt=now - timedelta(hours=20))
        n = 0
        for row in stale:
            row.clock_out = min(now, row.clock_in + timedelta(hours=9) + timedelta(minutes=row.break_minutes))
            row.break_started, row.auto_closed = None, True
            row.save(update_fields=['clock_out', 'break_started', 'auto_closed'])
            n += 1
        self.stdout.write(f'Closed {n} forgotten attendance day(s); idle rules applied.')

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
