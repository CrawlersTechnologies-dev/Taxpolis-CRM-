from datetime import date, timedelta

from django.core import mail
from django.db import connection
from django.utils import timezone

from audit.models import AuditEntry
from billing.models import Invoice, Payment
from cases import services as case_services
from cases.models import Case, CaseReview
from filing.models import CaseFiling
from tickets.models import Ticket
from work.models import Notification

from . import payroll
from .models import Employee, Incentive, IncentiveRates, Payslip
from .tests import HrTestCase


class IncentiveTests(HrTestCase):
    def setUp(self):
        super().setUp()
        Employee.objects.filter(pk=self.emp.pk).update(join_date=date(2024, 1, 3))
        self.months = payroll.month_list(timezone.now())
        self.last = self.months[1]

    def add(self, who=None, **extra):
        body = {'employee': self.emp.emp_id, 'month': self.last, 'type': 'Spot award', 'amount': 5000, 'reason': '8 clients converted', **extra}
        return self.mgr('post', 'incentives', body, who=who)

    def test_hr_adds_it_and_it_waits_for_the_owner_who_is_told(self):
        r = self.add()
        self.assertEqual((r.status_code, r.json()['status'], r.json()['amount']), (201, 'pending', 5000))
        self.assertTrue(Notification.objects.filter(recipient=self.owner, text__contains='needs approval').exists())
        self.assertTrue(AuditEntry.objects.filter(action='hr.incentive').exists())
        d = self.mgr('get', f'incentives?month={self.last}').json()
        self.assertEqual((d['kpis']['pending_n'], d['kpis']['approved_n'], d['can_approve']), (1, 0, False))
        slip = self.mgr('get', f'payroll/{self.emp.emp_id}/{self.last}').json()
        self.assertEqual(slip.get('inc', 0), 0)  # not approved: not in the pay

    def test_the_owner_approves_and_it_joins_that_months_pay_and_my_hr(self):
        before = self.mgr('get', f'payroll/{self.emp.emp_id}/{self.last}').json()['net']
        iid = self.add().json()['id']
        self.assertEqual(self.mgr('post', f'incentives/{iid}/decide', {'action': 'approve'}).status_code, 403)  # HR cannot approve
        r = self.mgr('post', f'incentives/{iid}/decide', {'action': 'approve'}, who=self.owner)
        self.assertEqual((r.status_code, r.json()['status']), (200, 'approved'))
        slip = self.mgr('get', f'payroll/{self.emp.emp_id}/{self.last}').json()
        self.assertEqual((slip['inc'], slip['net']), (5000, before + 5000))
        self.assertTrue(Notification.objects.filter(recipient=self.anita, text__contains='You earned a spot award of ₹5,000').exists())
        mine = self.mgr('get', 'me/hr', who=self.anita).json()['incentives']
        self.assertEqual([(i['type'], i['amount'], i['status']) for i in mine], [('Spot award', 5000, 'approved')])
        self.assertEqual(self.mgr('post', f'incentives/{iid}/decide', {'action': 'approve'}, who=self.owner).status_code, 400)  # already decided

    def test_the_payslip_email_and_frozen_figures_include_it(self):
        self.add(who=self.owner)  # the Owner's own entries are approved at once
        self.mgr('post', 'payroll/send', {'month': self.last})
        self.assertIn('Incentives: +Rs 5,000', mail.outbox[0].body)
        self.assertEqual(Payslip.objects.get().employee, self.emp)

    def test_a_month_whose_payslip_was_sent_cannot_take_a_late_approval(self):
        iid = self.add().json()['id']
        self.mgr('post', 'payroll/send', {'month': self.last})
        r = self.mgr('post', f'incentives/{iid}/decide', {'action': 'approve'}, who=self.owner)
        self.assertEqual(r.status_code, 400)
        self.assertIn('already sent', str(r.json()))
        self.assertEqual(Incentive.objects.get().status, 'pending')

    def test_rejecting_tells_the_person_who_added_it(self):
        iid = self.add().json()['id']
        self.mgr('post', f'incentives/{iid}/decide', {'action': 'reject'}, who=self.owner)
        self.assertEqual(Incentive.objects.get().status, 'rejected')
        self.assertTrue(Notification.objects.filter(recipient=self.hr_person, text__contains='was rejected').exists())
        self.assertEqual(self.mgr('get', 'me/hr', who=self.anita).json()['incentives'], [])  # a rejected one is not shown to the employee

    def test_the_amount_is_stored_encrypted(self):
        self.add()
        with connection.cursor() as c:
            c.execute('select amount_enc from hr_incentive')
            self.assertNotIn('5000', c.fetchone()[0])

    def test_checks_and_who_may_use_it(self):
        for extra in ({'amount': 0}, {'amount': 'lots'}, {'amount': 2_000_000}, {'reason': ''}, {'type': 'Gift'}, {'month': '2019-01'}, {'employee': 'TP-E999'}):
            self.assertEqual(self.add(**extra).status_code, 400, extra)
        for who in (self.anita, self.support, self.compliance):
            self.assertEqual(self.mgr('get', 'incentives', who=who).status_code, 403, who.role)
            self.assertEqual(self.add(who=who).status_code, 403)
        self.assertEqual(Incentive.objects.count(), 0)

    def test_editing_an_approved_one_is_for_the_owner(self):
        iid = self.add(who=self.owner).json()['id']
        body = {'employee': self.emp.emp_id, 'month': self.last, 'type': 'Spot award', 'amount': 7000, 'reason': 'Raised after review'}
        self.assertEqual(self.mgr('put', f'incentives/{iid}', body).status_code, 403)
        r = self.mgr('put', f'incentives/{iid}', body, who=self.owner)
        self.assertEqual((r.status_code, r.json()['amount']), (200, 7000))

    def test_rates_default_change_and_are_checked(self):
        d = self.mgr('get', 'incentives').json()
        self.assertEqual(d['rates']['caller'], {'perConv': 300, 'perPaid': 500})
        r = self.mgr('put', 'incentives/rates', {'rates': {'caller': {'perConv': 350}, 'cpa': {'perFiled': 450}}})
        self.assertEqual((r.status_code, r.json()['rates']['caller'], r.json()['rates']['cpa']), (200, {'perConv': 350, 'perPaid': 500}, {'perFiled': 450}))
        self.assertTrue(AuditEntry.objects.filter(action='hr.incentive_rates').exists())
        for bad in ({'caller': {'perConv': -1}}, {'caller': {'perConv': 'x'}}, {'caller': {'perConv': 999999}}):
            self.assertEqual(self.mgr('put', 'incentives/rates', {'rates': bad}).status_code, 400, bad)
        self.assertEqual(IncentiveRates.objects.first().data['caller']['perConv'], 350)

    def test_suggestions_come_from_real_results_and_the_rates(self):
        lead = case_services.get_or_create_case(self.lead_a, self.anita, '1040')[0]  # one case created for the agent
        inv = Invoice.objects.create(case=lead, number='INV-1', fee=100)
        Payment.objects.create(invoice=inv, amount=100, method='Zelle', by=self.owner)
        d = self.mgr('get', 'incentives').json()
        s = {x['emp_id']: x for x in d['suggestions']}[self.emp.emp_id]
        self.assertEqual(s['amount'], 300 + 500)
        self.assertIn('1 per lead converted to a case × ₹300', s['basis'])
        self.mgr('put', 'incentives/rates', {'rates': {'caller': {'perConv': 100, 'perPaid': 0}}})
        self.assertEqual({x['emp_id']: x for x in self.mgr('get', 'incentives').json()['suggestions']}[self.emp.emp_id]['amount'], 100)

    def test_suggesting_other_teams_uses_their_own_measure(self):
        sup = Employee.objects.create(profile=self.support, designation='Client support executive', status='Active', join_date=date(2025, 1, 3), gross='20000')
        t = Ticket.objects.create(lead=self.lead_a, subject='x', channel='Portal', category='Other', source='client', owner=self.support)
        Ticket.objects.filter(pk=t.pk).update(status='closed', closed_at=timezone.now())
        got = {x['emp_id']: x for x in self.mgr('get', 'incentives').json()['suggestions']}
        self.assertEqual(got[sup.emp_id]['amount'], 40)
        self.assertIn('1 per ticket resolved × ₹40', got[sup.emp_id]['basis'])

    def test_a_suggestion_is_added_as_an_incentive_with_the_auto_flag(self):
        self.add(auto=True)
        d = self.mgr('get', f'incentives?month={self.last}').json()
        self.assertTrue(d['rows'][0]['auto'])
