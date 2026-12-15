import datetime

from accounts.models import Role
from leads.test_api import LeadApiTestCase

from .models import ProtectedDetails

ROUTING, ACCOUNT = '021000021', '000123456789'


def future(days=20):
    return (datetime.date.today() + datetime.timedelta(days=days)).isoformat()


class TaxPaymentTests(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        self.billing = self.person(Role.BILLING, 'Bina B.')
        self.url = f'/api/leads/{self.lead_a.lead_id}/protected'
        self.as_(self.owner).put(self.url, {'bank_name': 'Chase', 'bank_routing': ROUTING, 'bank_account': ACCOUNT, 'bank_account_type': 'savings'}, format='json')

    def put(self, who, body):
        return self.as_(who).put(self.url, body, format='json')

    def test_auto_withdrawal_needs_a_future_date_and_an_account_and_keeps_the_amount(self):
        r = self.put(self.owner, {'pay_method': 'auto_withdrawal', 'pay_amount': '1,250.50', 'pay_date': future()})
        self.assertEqual(r.status_code, 200, r.content)
        pay = r.json()['pay']
        self.assertEqual((pay['method'], pay['amount'], pay['same_account']), ('auto_withdrawal', '1250.50', True))
        self.assertEqual(r.json()['bank_account_type'], 'savings')
        self.assertEqual(self.put(self.owner, {'pay_date': ''}).status_code, 400)  # the debit date can't be removed while auto withdrawal is on
        self.assertEqual(self.put(self.owner, {'pay_date': '2020-01-01'}).status_code, 400)
        self.assertEqual(self.put(self.owner, {'pay_amount': 'lots'}).status_code, 400)
        # a different account to debit
        r = self.put(self.owner, {'pay_same_account': False})
        self.assertEqual(r.status_code, 400)  # no account given yet
        r = self.put(self.owner, {'pay_same_account': False, 'pay_bank_name': 'Citi', 'pay_routing': ROUTING, 'pay_account': '555566667777', 'pay_account_type': 'checking'})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((r.json()['pay']['masked'], r.json()['pay']['account_type']), ('••••7777', 'checking'))
        self.assertEqual(self.as_(self.owner).post(self.url + '/reveal', {'field': 'pay_account', 'reason': 'setting up the debit'}, format='json').json()['value'], '555566667777')
        self.assertEqual(self.as_(self.billing).post(self.url + '/reveal', {'field': 'pay_account', 'reason': 'setting up the debit'}, format='json').status_code, 403)

    def test_direct_pay_and_clearing(self):
        r = self.put(self.owner, {'pay_method': 'direct_pay', 'pay_amount': '300'})
        self.assertEqual((r.status_code, r.json()['pay']['method_label'], r.json()['pay']['amount']), (200, 'IRS Direct Pay', '300.00'))
        self.assertEqual(self.put(self.owner, {'pay_method': 'cheque'}).status_code, 400)
        r = self.put(self.owner, {'pay_method': ''})
        self.assertEqual((r.json()['pay']['method'], r.json()['pay']['amount']), ('', None))

    def test_auto_withdrawal_from_the_refund_account_needs_that_account(self):
        d = ProtectedDetails.objects.get()
        d.bank_account, d.bank_last4 = None, ''
        d.save()
        self.assertEqual(self.put(self.owner, {'pay_method': 'auto_withdrawal', 'pay_date': future()}).status_code, 400)

    def test_account_type_is_checked(self):
        self.assertEqual(self.put(self.owner, {'bank_account_type': 'brokerage'}).status_code, 400)
        self.assertEqual(self.put(self.owner, {'bank_account_type': 'Checking'}).json()['bank_account_type'], 'checking')
