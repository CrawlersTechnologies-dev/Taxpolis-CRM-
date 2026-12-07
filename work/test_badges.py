from django.core.cache import cache

from accounts.models import Role
from cases import services as case_services
from cases.models import CaseStatus
from leads.test_api import LeadApiTestCase

from .models import Notification


class SidebarCounterTests(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.billing = self.person(Role.BILLING, 'Bina L.')
        self.hr = self.person(Role.HR, 'Hari R.')
        self.case = case_services.get_or_create_case(self.lead_a, self.anita, '1040')[0]

    def badges(self, who):
        return self.as_(who).get('/api/work/badges').json()

    def at(self, status, **extra):
        self.case.status = status
        for k, v in extra.items():
            setattr(self.case, k, v)
        self.case.save()

    def test_process_sees_submitted_files_on_review_and_cases(self):
        self.at(CaseStatus.SUBMITTED)
        b = self.badges(self.process)
        self.assertEqual((b['review'][0], b['cases'][0]), (1, 1))

    def test_billing_counts_files_waiting_for_an_invoice_or_payment_confirmation(self):
        self.at(CaseStatus.BILLING)
        self.assertEqual(self.badges(self.billing)['billing'], [1, ''])
        self.at(CaseStatus.PAID)
        self.assertEqual(self.badges(self.billing)['cases'], [1, ''])
        self.at(CaseStatus.INVOICED)
        self.assertNotIn('billing', self.badges(self.billing))

    def test_a_cpa_counts_files_to_quote_and_to_file_but_not_other_cpas_files(self):
        self.at(CaseStatus.CPA_REVIEW, review_cpa=self.cpa)
        b = self.badges(self.cpa)
        self.assertEqual((b['cpadesk'][0], b['cpaleads'][0], b['cases'][0]), (1, 1, 1))
        other = self.person(Role.CPA, 'Other CPA')
        self.at(CaseStatus.IN_PROGRESS, exec_cpa=other)
        self.assertNotIn('cpadesk', self.badges(self.cpa))
        self.assertEqual(self.badges(other)['cpadesk'][0], 1)

    def test_support_counts_signatures_tickets_and_dues(self):
        from tickets.models import Ticket
        self.at(CaseStatus.ESIGN)
        Ticket.objects.create(lead=self.lead_a, subject='Where is my refund')
        b = self.badges(self.support)
        self.assertEqual((b['esign'][0], b['cases'][0], b['tickets'], b['leads'], b['dialer']), (1, 1, [1, 'red'], [1, 'red'], [1, 'red']))
        self.assertNotIn('esign', self.badges(self.anita))

    def test_unseen_client_messages_count_for_the_agent_who_owns_the_lead(self):
        from messaging.models import ClientMessage
        ClientMessage.objects.create(lead=self.lead_a, channel='whatsapp', direction='in', body='hi', seen=False)
        ClientMessage.objects.create(lead=self.lead_d, channel='whatsapp', direction='in', body='hello', seen=False)
        self.assertEqual(self.badges(self.anita)['comms'][0], 1)
        self.assertEqual(self.badges(self.support)['comms'][0], 2)
        self.assertEqual(self.badges(self.support)['inbox'][0], 2)

    def test_hr_counts_pending_leave(self):
        import datetime
        from hr.models import LeaveRequest
        LeaveRequest.objects.create(profile=self.anita, kind='Casual', from_date=datetime.date(2026, 12, 3), to_date=datetime.date(2026, 12, 3), days=1)
        self.assertEqual(self.badges(self.hr)['leave'][0], 1)
        self.assertNotIn('leave', self.badges(self.anita))

    def test_hr_counts_people_past_their_break_allowance_in_red(self):
        from datetime import date, timedelta
        from django.utils import timezone
        from hr import calc
        from hr.models import Attendance, BreakPolicy, Employee
        Employee.objects.create(profile=self.anita, designation='Calling agent', status='Active', join_date=date(2025, 1, 3), gross='30000')
        self.assertNotIn('hrbreak', self.badges(self.hr))
        cache.clear()
        p = BreakPolicy.get()
        now = timezone.now()
        Attendance.objects.create(profile=self.anita, date=calc.ist(now).date(), clock_in=now - timedelta(hours=9), clock_out=now,
                                  break_minutes=p.daily + p.extra + 30)
        self.assertEqual(self.badges(self.hr)['hrbreak'], [1, 'red'])
        self.assertNotIn('hrbreak', self.badges(self.anita))

    def test_hr_counts_the_open_inhouse_tickets_its_page_shows(self):
        from datetime import timedelta
        from django.utils import timezone
        from inhouse.models import InhouseTicket
        from visibility import rules
        t = InhouseTicket.objects.create(team='billing', raised_by=self.anita, raised_role='caller', category='Payment / dues',
                                         due_at=timezone.now() + timedelta(days=1))
        self.assertNotIn('inhouse', self.badges(self.hr))  # by default HR sees only its own tickets
        rules.save_inhouse({**rules.inhouse_settings(), 'hr': 'all'}, self.owner)
        self.assertEqual(self.badges(self.hr)['inhouse'], [1, ''])
        t.due_at = timezone.now() - timedelta(hours=1)
        t.save()
        self.assertEqual(self.badges(self.hr)['inhouse'], [1, 'red'])
        t.status = 'resolved'
        t.save()
        self.assertNotIn('inhouse', self.badges(self.hr))

    def test_an_empty_day_shows_no_counters(self):
        self.at(CaseStatus.CLOSED)
        b = self.badges(self.billing)
        self.assertNotIn('billing', b)
        self.assertNotIn('cases', b)


class HandOffBellTests(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        self.billing = self.person(Role.BILLING, 'Bina L.')
        self.case = case_services.get_or_create_case(self.lead_a, self.anita, '1040')[0]

    def bell(self, who):
        return list(Notification.objects.filter(recipient=who).values_list('text', flat=True))

    def test_sending_to_process_rings_process_and_the_owner_but_not_the_sender(self):
        self.case.docs_in_at = self.case.status_since
        self.case.save()
        case_services.agent_send_to_process(self.case, self.anita)
        self.assertEqual(self.bell(self.process), ['Imran Das sent to Process by Anita K.'])
        self.assertEqual(self.bell(self.owner), ['Imran Das sent to Process by Anita K.'])
        self.assertEqual(self.bell(self.anita), [])

    def test_a_quote_rings_billing_and_the_owner(self):
        self.case.status = CaseStatus.CPA_REVIEW
        self.case.review_cpa = self.cpa
        self.case.save()
        case_services.submit_quotation(self.case, [{'svc': 'Federal 1040', 'amt': 220}], 'ok', self.cpa)
        for who in (self.billing, self.owner):
            self.assertEqual(self.bell(who), ['Quotation for Imran Das ready for billing review'])
        self.assertEqual(self.bell(self.cpa), [])


class HomeCardTests(LeadApiTestCase):
    """The four cards at the top of My work count real files (they used to show 0 for CPA, Billing, Support and HR)."""

    def setUp(self):
        super().setUp()
        self.billing = self.person(Role.BILLING, 'Bina L.')
        self.case = case_services.get_or_create_case(self.lead_a, self.anita, '1040')[0]

    def cards(self, who):
        return dict(self.as_(who).get('/api/work/home').json()['cards'])

    def at(self, status, **extra):
        self.case.status = status
        for k, v in extra.items():
            setattr(self.case, k, v)
        self.case.save()

    def test_cpa_cards_count_that_cpas_own_files(self):
        self.at(CaseStatus.CPA_REVIEW, review_cpa=self.cpa)
        self.assertEqual(self.cards(self.cpa), {'To quote': 1, 'Filing work': 0, 'Ready to close': 0, 'Closed': 0})
        self.at(CaseStatus.VERIFIED, exec_cpa=self.cpa)
        self.assertEqual(self.cards(self.cpa)['Ready to close'], 1)
        other = self.person(Role.CPA, 'Other CPA')
        self.assertEqual(self.cards(other), {'To quote': 0, 'Filing work': 0, 'Ready to close': 0, 'Closed': 0})

    def test_billing_and_support_cards(self):
        self.at(CaseStatus.BILLING)
        self.assertEqual(self.cards(self.billing)['Invoices to review'], 1)
        self.at(CaseStatus.PAID)
        self.assertEqual(self.cards(self.billing)['Payments to confirm'], 1)
        self.at(CaseStatus.ESIGN)
        self.assertEqual(self.cards(self.support)['Signatures pending'], 1)

    def test_hr_cards(self):
        import datetime

        from hr.models import LeaveRequest
        hr = self.person(Role.HR, 'Hari R.')
        LeaveRequest.objects.create(profile=self.anita, kind='Casual', from_date=datetime.date(2026, 12, 3), to_date=datetime.date(2026, 12, 3), days=1)
        self.assertEqual(self.cards(hr)['Pending leave'], 1)
