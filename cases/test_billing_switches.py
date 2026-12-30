"""Admin → Case rules switches for Billing: changing the CPA's fee, the minimum fee, locking the payment link, and keeping a referral discount for later."""
from billing.models import Invoice

from .caserules import current
from .test_estimate import EstimateBase


class BillingSwitchTests(EstimateBase):
    def setUp(self):
        super().setUp()
        self.send(fee_min=300, fee_max=400)  # fee 350, range 300–400, with Billing now
        self.inv_url = f'/api/cases/{self.case.case_id}/invoice'
        self.fee_url = f'/api/cases/{self.case.case_id}/fee'

    def rule(self, **values):
        r = self.call(self.owner, 'put', '/api/admin/case-rules', values)
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def test_the_owner_sees_and_changes_the_switches_and_billing_cannot(self):
        r = self.call(self.owner, 'get', '/api/admin/case-rules').json()
        self.assertEqual((r['billing_fee_edit'], r['min_fee_on'], r['pay_link_locked']), (True, True, False))
        self.assertEqual(self.rule(billing_fee_edit=False, min_fee_on=False, pay_link_locked=True)['pay_link_locked'], True)
        self.assertEqual(self.call(self.billing, 'put', '/api/admin/case-rules', {'pay_link_locked': False}).status_code, 403)
        self.assertEqual(self.call(self.owner, 'put', '/api/admin/case-rules', {'min_fee_on': 'yes'}).status_code, 400)

    def test_billing_cannot_change_the_fee_when_turned_off(self):
        self.assertEqual(self.call(self.billing, 'post', self.fee_url, {'fee': 330, 'reason': 'Agreed with the client'}).status_code, 200)
        self.rule(billing_fee_edit=False)
        r = self.call(self.billing, 'post', self.fee_url, {'fee': 320, 'reason': 'Agreed with the client'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('turned off', r.json()['detail'])
        self.assertEqual(self.call(self.billing, 'get', f'/api/cases/{self.case.case_id}').json()['billingRules']['feeEdit'], False)

    def test_the_minimum_fee_limits_the_discount_only_while_it_is_on(self):
        self.assertEqual(self.call(self.billing, 'post', self.inv_url, {'discount': 100, 'channel': 'Email + portal'}).status_code, 400)  # 250 < 300
        self.rule(min_fee_on=False)
        r = self.call(self.billing, 'post', self.inv_url, {'discount': 100, 'channel': 'Email + portal'})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(float(Invoice.objects.get(case=self.case).total), 250.0)

    def test_a_locked_link_always_sends_the_default_and_billing_cannot_change_it(self):
        r = current(); r.default_pay_link = 'https://pay.example.com/official'; r.save()
        self.rule(pay_link_locked=True)
        self.call(self.billing, 'post', self.inv_url, {'discount': 0, 'channel': 'Email + portal', 'pay_link': 'https://evil.example.com/x'})
        self.assertEqual(Invoice.objects.get(case=self.case).pay_link, 'https://pay.example.com/official')
        self.assertEqual(self.call(self.billing, 'post', f'/api/cases/{self.case.case_id}/pay-link', {'pay_link': 'https://evil.example.com/y'}).status_code, 400)
        self.assertEqual(self.call(self.owner, 'post', f'/api/cases/{self.case.case_id}/pay-link', {'pay_link': 'https://pay.example.com/new'}).status_code, 200)
