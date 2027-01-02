from messaging.testutil import give_mailboxes
"""Payment link: the Owner sets a default in Admin → Case rules, Billing may paste one per invoice, the client gets it by email and in the portal."""
from django.core import mail

from billing.models import Invoice

from .caserules import current
from .test_estimate import EstimateBase


class PayLinkTests(EstimateBase):
    def setUp(self):
        super().setUp()
        self.send()  # the estimate goes to Billing
        self.inv_url = f'/api/cases/{self.case.case_id}/invoice'
        give_mailboxes(self)  # client emails go only from the sender's own mailbox

    def test_the_owner_sets_a_default_link_and_a_bad_one_is_refused(self):
        r = self.call(self.owner, 'put', '/api/admin/case-rules', {'pay_link': 'https://pay.example.com/taxpolis'})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['pay_link'], 'https://pay.example.com/taxpolis')
        self.assertEqual(self.call(self.owner, 'put', '/api/admin/case-rules', {'pay_link': 'javascript:alert(1)'}).status_code, 400)
        self.assertEqual(self.call(self.billing, 'put', '/api/admin/case-rules', {'pay_link': 'https://x.example.com'}).status_code, 403)

    def test_the_invoice_uses_billings_link_or_else_the_default_and_the_email_carries_it(self):
        r = current(); r.default_pay_link = 'https://pay.example.com/default'; r.save()
        res = self.call(self.billing, 'post', self.inv_url, {'discount': 0, 'channel': 'Email + portal'})
        self.assertEqual(res.status_code, 200, res.content)
        inv = Invoice.objects.get(case=self.case)
        self.assertEqual(inv.pay_link, 'https://pay.example.com/default')
        self.assertIn('https://pay.example.com/default', mail.outbox[-1].body)

    def test_billing_can_paste_its_own_link_and_change_it_later(self):
        res = self.call(self.billing, 'post', self.inv_url, {'discount': 0, 'channel': 'Email + portal', 'pay_link': 'https://paypal.me/taxpolis/350'})
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()['invoice']['payLink'], 'https://paypal.me/taxpolis/350')
        changed = self.call(self.billing, 'post', f'/api/cases/{self.case.case_id}/pay-link', {'pay_link': 'https://buy.stripe.com/abc'})
        self.assertEqual(changed.status_code, 200, changed.content)
        self.assertEqual(Invoice.objects.get(case=self.case).pay_link, 'https://buy.stripe.com/abc')
        self.assertEqual(self.call(self.billing, 'post', f'/api/cases/{self.case.case_id}/pay-link', {'pay_link': 'not a link'}).status_code, 400)

    def test_the_portal_tells_the_client_to_use_the_pay_button_only_when_there_is_a_link(self):
        from portal.data import case_json
        self.call(self.billing, 'post', self.inv_url, {'discount': 0, 'channel': 'Email + portal', 'pay_link': 'https://paypal.me/taxpolis/350'})
        self.case.refresh_from_db()
        self.assertIn('Pay button', case_json(self.case)['sub'] if 'sub' in case_json(self.case) else str(case_json(self.case)))
        Invoice.objects.filter(case=self.case).update(pay_link='')
        self.case.refresh_from_db()
        self.assertNotIn('Pay button', str(case_json(self.case)))
