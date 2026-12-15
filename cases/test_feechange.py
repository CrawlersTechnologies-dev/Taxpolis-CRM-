from audit.models import AuditEntry
from work.models import Notification

from billing.models import Invoice

from .models import CaseQuote
from .test_clientcopy import ClientCopyTests as Base


class FeeChangeTests(Base):
    """Billing changes the estimation fee after talking to the client: inside the CPA's range, with a reason, logged, the CPA told."""
    locals().update({name: None for name in dir(Base) if name.startswith('test_')})

    def setUp(self):
        super().setUp()
        CaseQuote.objects.filter(case=self.case).update(fee_min=250, fee_max=400)
        self.fee = f'/api/cases/{self.case.case_id}/fee'

    def change(self, fee, reason='Client asked for a lower fee', who=None):
        return self.call(who or self.billing, 'post', self.fee, {'fee': fee, 'reason': reason})

    def test_billing_changes_the_fee_before_the_invoice(self):
        r = self.change(275)
        self.assertEqual(r.status_code, 200, r.content)
        q = CaseQuote.objects.get()
        self.assertEqual((float(q.total_amount), [l['amt'] for l in q.lines]), (275.0, [200.0, 75.0]))  # the difference goes on the last line
        self.assertEqual(r.json()['quote']['total'], 275.0)
        self.assertTrue(self.case.history.filter(text__contains='Fee changed from $300.00 to $275.00 by Bill · Client asked').exists())
        self.assertTrue(Notification.objects.filter(recipient=self.cpa, text__contains='$300.00 to $275.00').exists())
        self.assertTrue(AuditEntry.objects.filter(action='billing.fee_change').exists())

    def test_it_must_stay_in_the_cpas_range_and_needs_a_reason(self):
        for fee, reason, word in ((200, 'x' * 10, 'minimum'), (500, 'x' * 10, 'maximum'), (300, 'x' * 10, 'same'), (275, '', 'why'), (0, 'x' * 10, 'zero'), ('lots', 'x' * 10, 'amount')):
            r = self.change(fee, reason)
            self.assertEqual(r.status_code, 400, (fee, r.content))
        self.assertEqual(float(CaseQuote.objects.get().total_amount), 300.0)

    def test_only_billing_and_the_owner(self):
        for who in (self.agent, self.cpa):
            self.assertIn(self.change(275, who=who).status_code, (403, 404))
        self.assertEqual(self.change(275, who=self.owner).status_code, 200)

    def test_after_the_invoice_it_changes_the_invoice_too_until_a_payment_is_made(self):
        r = self.call(self.billing, 'post', f'/api/cases/{self.case.case_id}/invoice', {'discount': 20, 'channel': 'Email + portal'})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self.change(320).status_code, 200)
        inv = Invoice.objects.get()
        self.assertEqual((float(inv.fee), float(inv.total)), (320.0, 300.0))
        self.assertEqual(float(CaseQuote.objects.get().total_amount), 320.0)
        self.call(self.billing, 'post', f'/api/cases/{self.case.case_id}/payments', {'amount': 50, 'method': 'Zelle'})
        r = self.change(310)
        self.assertEqual(r.status_code, 400)
        self.assertIn('payment was already recorded', r.json()['detail'])

    def test_a_client_version_made_for_the_old_total_is_dropped(self):
        self.edit()  # Billing worded the fee for the client (total 300)
        self.assertIsNotNone(CaseQuote.objects.get().client_lines)
        self.change(275)
        self.assertIsNone(CaseQuote.objects.get().client_lines)
