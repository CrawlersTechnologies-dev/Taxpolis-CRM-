from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from accounts.models import Profile, Role
from leads.models import Lead, LeadSource
from work.models import Notification, Task

from .core import DEMO_DOMAIN, has_demo_data


def run(*args):
    out = StringIO()
    call_command('seed_demo', *args, stdout=out)
    return out.getvalue()


HISTORY_LEADS = 42  # 7 earlier-year clients + 35 more cases this year, made by seeding/extra.py


class SeedDemoTests(TestCase):
    def setUp(self):
        # Real rows that must survive everything the command does.
        self.owner = Profile.objects.create(email='boss@real.com', full_name='Boss', role=Role.OWNER, status='active')
        self.agent = Profile.objects.create(email='agent@real.com', full_name='Real Agent', role=Role.CALLER, status='active')
        self.real_lead = Lead.objects.create(name='Real Person', phone='2145550142', email='real@person.com',
                                             source=LeadSource.objects.get(prefix='MT'), owner=self.agent)

    def test_seed_adds_marked_sample_data(self):
        run('--leads', '40')
        demo_leads = Lead.objects.filter(email_key__endswith='@' + DEMO_DOMAIN)
        self.assertEqual(demo_leads.count(), 40 + HISTORY_LEADS)  # the 40 asked for, plus the leads behind the sample history (see extra.py)
        self.assertEqual(Profile.objects.filter(email__endswith='@' + DEMO_DOMAIN).count(), 11)
        self.assertTrue(Task.objects.exists())
        self.assertTrue(Notification.objects.filter(recipient=self.owner).exists())
        # The real agent was given some of the leads so a real sign-in has work to do.
        self.assertTrue(Lead.objects.filter(owner=self.agent).exclude(pk=self.real_lead.pk).exists())

    def test_seeding_twice_is_refused(self):
        run('--leads', '10')
        with self.assertRaises(CommandError):
            run('--leads', '10')

    def test_wipe_removes_only_the_sample_data(self):
        run('--leads', '30')
        run('--wipe')
        self.assertFalse(has_demo_data())
        self.assertEqual(Lead.objects.count(), 1)
        self.assertTrue(Lead.objects.filter(pk=self.real_lead.pk).exists())
        self.assertEqual(set(Profile.objects.values_list('email', flat=True)), {'boss@real.com', 'agent@real.com'})
        self.assertEqual(Task.objects.count(), 0)
        self.assertEqual(Notification.objects.count(), 0)

    def test_it_can_be_wiped_and_seeded_again(self):
        run('--leads', '12')
        run('--wipe')
        run('--leads', '12')
        self.assertEqual(Lead.objects.filter(email_key__endswith='@' + DEMO_DOMAIN).count(), 12 + HISTORY_LEADS)

    def test_bad_lead_count_is_refused(self):
        with self.assertRaises(CommandError):
            run('--leads', '0')


class SeedInternalTicketsTests(TestCase):
    def setUp(self):
        self.owner = Profile.objects.create(email='boss@real.com', full_name='Boss', role=Role.OWNER, status='active')
        run('--leads', '40')

    def test_internal_tickets_are_seeded_in_every_state_and_wiped_with_the_rest(self):
        from inhouse.models import InhouseTicket
        mine = InhouseTicket.objects.filter(lead__email_key__endswith='@' + DEMO_DOMAIN)
        self.assertEqual(mine.count(), 9)
        self.assertEqual({t.status for t in mine}, {'open', 'working', 'resolved'})
        self.assertEqual({t.team for t in mine}, {'billing', 'process', 'cpa', 'caller'})
        self.assertTrue(all(t.messages.exists() and t.case_id for t in mine))
        self.assertTrue(all(t.closed_at and t.closed_by_id for t in mine.filter(status='resolved')))
        run('--wipe')
        self.assertEqual(InhouseTicket.objects.count(), 0)

    def test_the_screen_reads_them_from_the_backend(self):
        from accounts.tests import sign_in
        from rest_framework.test import APIClient
        c = APIClient()
        sign_in(c, self.owner, aal='aal2')
        d = c.get('/api/inhouse?filter=all').json()
        self.assertEqual(len(d['rows']), 9)
        self.assertEqual(d['counts']['resolved'], 3)
        self.assertTrue(any(t['overdue'] for t in d['rows']))


class SeedLiveBoardTests(TestCase):
    def test_the_sample_team_shows_several_live_states(self):
        from django.utils import timezone
        from hr.models import Attendance
        Profile.objects.create(email='boss@real.com', full_name='Boss', role=Role.OWNER, status='active')
        run('--leads', '20')
        rows = Attendance.objects.filter(profile__email__endswith='@' + DEMO_DOMAIN, date=timezone.localdate())
        self.assertTrue(rows.filter(clock_out__isnull=True, break_kind='Tea').exists())  # a break they took
        self.assertTrue(rows.filter(clock_out__isnull=False).exists())  # already clocked out today
        self.assertTrue(rows.filter(clock_out__isnull=True, break_started__isnull=True).exists())  # working


class SeedCallsTests(TestCase):
    def test_sample_calls_are_seeded_over_the_last_ten_days_and_wiped_with_the_rest(self):
        from datetime import timedelta
        from django.utils import timezone
        from leads.models import LeadCall
        Profile.objects.create(email='boss@real.com', full_name='Boss', role=Role.OWNER, status='active')
        run('--leads', '40')
        calls = LeadCall.objects.all()
        self.assertGreater(calls.count(), 10)
        self.assertTrue(all(c.by_id and c.at > timezone.now() - timedelta(days=11) for c in calls))
        run('--wipe')
        self.assertEqual(LeadCall.objects.count(), 0)


class SeedClientActivityTests(TestCase):
    def test_sample_clients_have_an_activity_feed_that_is_wiped_with_the_rest(self):
        from portal.activity import ClientActivity
        Profile.objects.create(email='boss@real.com', full_name='Boss', role=Role.OWNER, status='active')
        run('--leads', '40')
        self.assertGreater(ClientActivity.objects.count(), 10)
        self.assertTrue(ClientActivity.objects.filter(event='upload').exists())
        run('--wipe')
        self.assertEqual(ClientActivity.objects.count(), 0)


class SeedHistoryTests(TestCase):
    """The richer sample data: earlier years, old-sheet files, every stage, and the features that need history."""

    def setUp(self):
        Profile.objects.create(email='boss@real.com', full_name='Boss', role=Role.OWNER, status='active')
        run('--leads', '40')

    def test_returning_clients_have_last_years_file_and_old_sheet_files(self):
        from cases.models import Case, current_tax_year
        from filing.models import PastFile
        earlier = Case.objects.filter(tax_year=current_tax_year() - 1, status='closed')
        self.assertEqual(earlier.count(), 7)
        self.assertTrue(all(c.exec_cpa_id and c.agent_id and c.invoice.paid > 0 for c in earlier))  # who handled it, and what the client paid
        self.assertEqual(PastFile.objects.filter(note='[sample]').count(), 11)
        linked = Case.objects.exclude(old_file_nos='').filter(tax_year=current_tax_year())
        self.assertGreaterEqual(linked.count(), 3)  # returning clients whose old file is already linked
        self.assertEqual(sum(1 for c in linked if c.old_file_nos.split(',')[0].startswith('TP-18')), linked.count())

    def test_every_stage_is_represented_with_the_states_the_screens_filter_on(self):
        from cases.models import Case
        from filing.models import CaseFiling
        got = set(Case.objects.values_list('status', flat=True))
        self.assertTrue({'link_shared', 'submitted', 'returned', 'resubmission', 'cpa_review', 'billing', 'invoiced', 'paid', 'in_progress', 'esign', 'verified', 'filed', 'closed'} <= got)
        self.assertTrue({'received', 'accepted', 'rejected', 'done', 'filed'} <= set(CaseFiling.objects.values_list('fed_status', flat=True)))
        self.assertTrue(Case.objects.filter(return_kind='AMD').exists() and Case.objects.filter(extension_filed=True).exists())
        self.assertTrue(CaseFiling.objects.filter(method='Paper filing').exists())
        self.assertTrue(Case.objects.exclude(bill_disposition='').exists())
        self.assertGreaterEqual(len({tuple(c.file_types) for c in Case.objects.all()}), 4)  # several file types, including none set

    def test_money_referrals_and_hr_history_exist_and_wipe_cleanly(self):
        from billing.models import Invoice, Payment, Referral, ReferralAsk
        from filing.models import PastFile
        from hr.models import Incentive
        self.assertTrue(Invoice.objects.exists() and Payment.objects.count() > 5)
        self.assertTrue(Referral.objects.filter(paid_at__isnull=False).exists() and ReferralAsk.objects.exists())
        self.assertEqual({i.status for i in Incentive.objects.all()}, {'approved', 'pending', 'rejected'})
        run('--wipe')
        self.assertEqual((PastFile.objects.count(), Incentive.objects.count(), Referral.objects.count()), (0, 0, 0))

    def test_process_can_see_the_old_file_box_working_on_submitted_files(self):
        from cases.filetypes import matches
        from cases.models import Case
        sub = list(Case.objects.filter(status='submitted', lead__email_key__endswith='.now@' + DEMO_DOMAIN).order_by('case_id'))
        self.assertGreaterEqual(len(sub), 2)
        self.assertTrue(any(c.old_file_nos for c in sub))  # one already linked
        self.assertTrue(any(not c.old_file_nos and matches(c) for c in sub))  # one with a 'Possible old file' suggestion
