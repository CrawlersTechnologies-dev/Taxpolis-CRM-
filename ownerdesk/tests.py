from datetime import timedelta

from django.core import mail
from django.utils import timezone

from audit.models import AuditEntry
from cases.models import Case
from leads.models import Lead, LeadEvent
from leads.test_api import LeadApiTestCase


class OwnerDeskTests(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        Lead.objects.filter(pk=self.lead_d.pk).update(last_touch_at=timezone.now() - timedelta(hours=30))
        self.case = Case.objects.create(case_id='TX-9001', lead=self.lead_a, status='invoiced', agent=self.anita, ref_code='ab')
        Case.objects.filter(pk=self.case.pk).update(status_since=timezone.now() - timedelta(days=9))
        LeadEvent.objects.create(lead=self.lead_a, kind='remark', text='Called, will send the W-2', by=self.anita)

    def get(self, who, path):
        return self.as_(who).get('/api/owner/' + path)

    def test_dashboard_counts_and_exceptions(self):
        d = self.get(self.owner, 'dashboard').json()
        k = d['kpis']
        self.assertEqual((k['cases'], k['open_cases'], k['overdue_cases']), (1, 1, 1))
        self.assertEqual(d['by_step'], [{'label': 'Payment', 'n': 1}])
        self.assertEqual(d['by_agent'], [{'name': 'Anita K.', 'n': 1}])
        titles = [e[1] for e in d['exceptions']]
        self.assertIn('Untouched lead: Varun S.', titles)
        self.assertTrue(any(t.startswith('Imran Das: invoiced') for t in titles))
        self.assertTrue(d['billing_connected'])

    def test_daily_and_email_to_self(self):
        d = self.get(self.owner, 'daily').json()
        self.assertTrue(any(l.startswith('Open cases: 1') for l in d['lines']))
        r = self.as_(self.owner).post('/api/owner/daily/send', {}, format='json')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(mail.outbox[0].to, [self.owner.email])
        self.assertTrue(AuditEntry.objects.filter(action='owner.daily.send').exists())

    def test_scorecards(self):
        rows = {r['name']: r for r in self.get(self.owner, 'scorecards').json()['rows']}
        self.assertEqual(rows['Anita K.']['output'], '0 calls · 1 links shared')
        self.assertIn(rows['Anita K.']['today'], ('', 'Present', 'Absent'))
        self.assertEqual(rows['Anita K.']['compliance'], 100)

    def test_others_refused(self):
        for who in (self.anita, self.support, self.compliance, self.cpa):
            for path in ('dashboard', 'daily', 'scorecards'):
                self.assertEqual(self.get(who, path).status_code, 403, path)
            self.assertEqual(self.as_(who).post('/api/owner/daily/send', {}, format='json').status_code, 403)
        self.assertEqual(len(mail.outbox), 0)

    def test_revenue_counts_money_received_and_what_is_still_owed(self):
        from decimal import Decimal
        from billing.models import Invoice, Payment
        inv = Invoice.objects.create(case=self.case, number='INV-7001', fee=Decimal('200'), discount=Decimal('20'), shared_at=timezone.now() - timedelta(days=9))
        Payment.objects.create(invoice=inv, amount=Decimal('80'), method='Zelle')
        Payment.objects.create(invoice=inv, amount=Decimal('50'), method='Wise', at=timezone.now() - timedelta(days=40))
        r = self.get(self.owner, 'dashboard').json()['revenue']
        self.assertEqual((r['month'], r['total'], r['outstanding'], r['outstanding_count'], r['overdue'], r['discounts']), (80.0, 130.0, 50.0, 1, 1, 20.0))
        self.assertEqual(len(r['chart']), 12)  # the last twelve weeks
        self.assertEqual(r['chart'][-1]['amount'], 80.0)
        self.assertEqual(sum(w['amount'] for w in r['chart']), 130.0)  # 40 days ago is still inside twelve weeks
        daily = self.get(self.owner, 'daily').json()
        self.assertTrue(any(l.startswith('Revenue received this month: $80.00') for l in daily['lines']))
        self.assertEqual(self.get(self.anita, 'dashboard').status_code, 403)
