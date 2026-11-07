from billing.models import Invoice, Payment
from leads.test_api import LeadApiTestCase

from . import services
from .models import Case, CaseEvent
from audit.models import AuditEntry


class OwnerOverrideTests(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        self.case = services.get_or_create_case(self.lead_a, self.anita, '1040')[0]
        self.url = f'/api/admin/cases/{self.case.case_id}/override'

    def do(self, who=None, **body):
        body.setdefault('reason', 'Entered by mistake')
        return self.as_(who or self.owner).post(self.url, body, format='json')

    def test_only_the_owner_and_only_with_a_reason(self):
        for who in (self.anita, self.process, self.cpa, self.support):
            self.assertEqual(self.do(who, action='status', status='closed').status_code, 403, who.role)
        self.assertEqual(self.do(action='status', status='submitted', reason='').status_code, 400)
        self.assertEqual(self.do(action='status', status='submitted', reason='ok').status_code, 400)
        self.assertEqual(self.do(action='nothing').status_code, 400)
        self.assertEqual(self.as_(self.owner).post('/api/admin/cases/NOPE-1/override', {'action': 'status'}, format='json').status_code, 404)

    def test_change_the_agent_moves_the_lead_and_tells_both_agents(self):
        self.assertEqual(self.do(action='agent', agent=self.dev.pk).status_code, 200)
        self.case.refresh_from_db()
        self.lead_a.refresh_from_db()
        self.assertEqual((self.case.agent, self.lead_a.owner), (self.dev, self.dev))
        from work.models import Notification
        self.assertTrue(Notification.objects.filter(recipient=self.anita, text__contains='now with Dev S.').exists())
        self.assertTrue(CaseEvent.objects.filter(case=self.case, kind='admin', text__contains='Agent changed from Anita K. to Dev S.').exists())
        self.assertTrue(AuditEntry.objects.filter(action='case.override').exists())
        self.assertEqual(self.do(action='agent', agent=self.dev.pk).status_code, 400)
        self.assertEqual(self.do(action='agent', agent=self.process.pk).status_code, 400)  # not an agent

    def test_move_the_stage_and_closing_stamps_the_date(self):
        self.assertEqual(self.do(action='status', status='cpa_review').status_code, 200)
        self.case.refresh_from_db()
        self.assertEqual(self.case.status, 'cpa_review')
        self.do(action='status', status='closed')
        self.case.refresh_from_db()
        self.assertIsNotNone(self.case.closed_at)
        self.do(action='status', status='billing')
        self.case.refresh_from_db()
        self.assertIsNone(self.case.closed_at)
        self.assertEqual(self.do(action='status', status='billing').status_code, 400)
        self.assertEqual(self.do(action='status', status='bogus').status_code, 400)

    def test_return_type_and_year(self):
        self.assertEqual(self.do(action='details', return_type='Federal + FBAR', tax_year=2024).status_code, 200)
        self.case.refresh_from_db()
        self.assertEqual((self.case.return_type, self.case.tax_year), ('Federal + FBAR', 2024))
        for bad in ({'tax_year': 1999}, {'tax_year': 'x'}, {'return_type': ''}):
            self.assertEqual(self.do(action='details', **{'return_type': 'Federal', 'tax_year': 2024, **bad}).status_code, 400)

    def test_invoice_correction_and_removing_a_wrong_payment(self):
        self.assertEqual(self.do(action='invoice', fee=100, discount=0).status_code, 400)  # no invoice yet
        inv = Invoice.objects.create(case=self.case, number='INV-9', fee=200, discount=0, shared_by=self.owner)
        Case.objects.filter(pk=self.case.pk).update(status='paid')
        pay = Payment.objects.create(invoice=inv, amount=200, method='Zelle', by=self.owner)
        self.assertEqual(self.do(action='invoice', fee=150, discount=0).status_code, 400)  # less than already paid
        r = self.do(action='void_payment', payment=pay.pk)
        self.assertEqual(r.status_code, 200)
        self.case.refresh_from_db()
        self.assertEqual(self.case.status, 'invoiced')
        self.assertEqual(self.do(action='invoice', fee=150, discount=20).status_code, 200)
        inv.refresh_from_db()
        self.assertEqual((float(inv.fee), float(inv.discount)), (150.0, 20.0))
        self.assertEqual(self.do(action='invoice', fee=100, discount=500).status_code, 400)
        self.assertEqual(self.do(action='invoice', fee='abc', discount=0).status_code, 400)

    def test_a_stripe_payment_cannot_be_removed_here(self):
        inv = Invoice.objects.create(case=self.case, number='INV-8', fee=100, shared_by=self.owner)
        pay = Payment.objects.create(invoice=inv, amount=100, method='Card', by=None, external_id='cs_test_1')
        self.assertEqual(self.do(action='void_payment', payment=pay.pk).status_code, 400)
        self.assertTrue(Payment.objects.filter(pk=pay.pk).exists())
