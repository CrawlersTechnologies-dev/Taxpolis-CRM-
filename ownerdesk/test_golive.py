from datetime import timedelta
from io import StringIO

from django.core import mail
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from accounts.models import Profile, Role
from audit.models import AuditEntry
from config.prodcheck import problems
from hr.models import Attendance
from inhouse.models import InhouseTicket

GOOD = {'DEBUG': False, 'SECRET_KEY': 'k' * 20 + 'Zq9' * 10, 'AUTH_TOKEN_SIGNING_KEY': 'x' * 48,
        'FIELD_ENCRYPTION_KEYS': ['Gqu_WQCSvgJxXC9FF99yyxmyAsQpD1WgG6FRzib1fhw='], 'DEV_VIEW_AS': False, 'ALLOWED_HOSTS': ['crm.taxpolis.com'],
        'CORS_ALLOWED_ORIGINS': ['https://crm.taxpolis.com'], 'PORTAL_URL': 'https://crm.taxpolis.com', 'EMAIL_BACKEND': 'django.core.mail.backends.smtp.EmailBackend',
        'EMAIL_HOST_USER': 'no-reply@taxpolis.com', 'GOOGLE_CLIENT_ID': 'abc.apps.googleusercontent.com', 'DB_ENGINE': 'django.db.backends.postgresql',
        'SECURE_SSL_REDIRECT': True}


class ProductionCheckTests(SimpleTestCase):
    def test_good_settings_have_no_problems(self):
        self.assertEqual(problems(GOOD), [])

    def test_each_unsafe_setting_is_reported(self):
        cases = {'DEBUG': True, 'SECRET_KEY': 'change-me', 'AUTH_TOKEN_SIGNING_KEY': 'short', 'FIELD_ENCRYPTION_KEYS': [], 'DEV_VIEW_AS': True,
                 'ALLOWED_HOSTS': ['*'], 'CORS_ALLOWED_ORIGINS': ['http://crm.taxpolis.com'], 'PORTAL_URL': 'http://localhost:5180',
                 'EMAIL_BACKEND': 'django.core.mail.backends.console.EmailBackend', 'GOOGLE_CLIENT_ID': '', 'DB_ENGINE': 'django.db.backends.sqlite3',
                 'SECURE_SSL_REDIRECT': False}
        for k, v in cases.items():
            self.assertTrue(problems({**GOOD, k: v}), k)

    def test_a_bad_encryption_key_is_reported(self):
        self.assertIn('not valid', ' '.join(problems({**GOOD, 'FIELD_ENCRYPTION_KEYS': ['nope']})))

    def test_all_problems_are_listed_together(self):
        self.assertGreaterEqual(len(problems({})), 8)


class JobsTests(TestCase):
    def setUp(self):
        self.owner = Profile.objects.create(email='o@t.local', full_name='Upaad', role=Role.OWNER)
        self.agent = Profile.objects.create(email='a@t.local', full_name='Anita', role=Role.CALLER)

    def run_jobs(self, *a):
        out = StringIO()
        call_command('run_jobs', *a, stdout=out)
        return out.getvalue()

    def test_forgotten_attendance_days_are_closed(self):
        now = timezone.now()
        Attendance.objects.create(profile=self.agent, date=now.date() - timedelta(days=1), clock_in=now - timedelta(hours=30), last_active=now - timedelta(hours=30))
        self.run_jobs()
        row = Attendance.objects.get()
        self.assertTrue(row.auto_closed and row.clock_out)

    def test_overdue_inhouse_tickets_are_escalated_once(self):
        from leads.models import Lead, LeadSource
        lead = Lead.objects.create(name='Imran', phone='4255550101', source=LeadSource.objects.get(prefix='MT'), owner=self.agent)
        t = InhouseTicket.objects.create(lead=lead, team='billing', raised_by=self.agent, raised_role='caller', category='Other', due_at=timezone.now() - timedelta(hours=1))
        self.run_jobs()
        self.assertIsNotNone(InhouseTicket.objects.get(pk=t.pk).escalated_at)

    def test_daily_summary_goes_to_the_owner_once_a_day(self):
        self.run_jobs('--daily')
        self.assertEqual([m.to for m in mail.outbox], [['o@t.local']])
        self.assertTrue(AuditEntry.objects.filter(action='owner.daily.auto').exists())
        self.assertIn('already sent', self.run_jobs('--daily'))
        self.assertEqual(len(mail.outbox), 1)

    def test_no_daily_mail_without_the_flag(self):
        self.run_jobs()
        self.assertEqual(mail.outbox, [])


class GoLiveCheckTests(TestCase):
    def test_a_development_setup_is_not_ready(self):
        out = StringIO()
        with self.assertRaises(CommandError):
            call_command('go_live_check', stdout=out)
        text = out.getvalue()
        self.assertIn('FIX', text)
        self.assertIn('Audit log is intact', text)
