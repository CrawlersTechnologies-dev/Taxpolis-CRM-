import datetime

from accounts.models import Role
from audit.models import AuditEntry
from leads.test_api import LeadApiTestCase

from .models import FamilyMember, ProtectedDetails

ROUTING, ACCOUNT, SPOUSE_SSN, KID_SSN = '021000021', '000123456789', '900-12-3456', '900-98-7654'


def future(days=20):
    return (datetime.date.today() + datetime.timedelta(days=days)).isoformat()


class FamilyAndTaxPaymentTests(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        self.billing = self.person(Role.BILLING, 'Bina B.')
        self.url = f'/api/leads/{self.lead_a.lead_id}/protected'
        self.fam = f'/api/leads/{self.lead_a.lead_id}/family'
        self.as_(self.owner).put(self.url, {'bank_name': 'Chase', 'bank_routing': ROUTING, 'bank_account': ACCOUNT, 'bank_account_type': 'savings'}, format='json')

    def put(self, who, body):
        return self.as_(who).put(self.url, body, format='json')

    def test_spouse_and_dependents_are_stored_encrypted_and_shown_masked(self):
        r = self.as_(self.owner).post(self.fam, {'kind': 'spouse', 'name': 'Priya Rao', 'dob': '1990-04-02', 'ssn': SPOUSE_SSN}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.as_(self.owner).post(self.fam, {'kind': 'dependent', 'name': 'Aarav Rao', 'relation': 'Son', 'dob': '2018-09-01', 'ssn': KID_SSN}, format='json')
        from django.db import connection
        with connection.cursor() as c:
            c.execute('select ssn from securedata_familymember')
            raw = [row[0] for row in c.fetchall()]
        self.assertEqual(len(raw), 2)
        self.assertTrue(all(v and '900123456' not in v and '900987654' not in v and '900-12' not in v for v in raw))  # ciphertext in the database, not the digits
        f = self.as_(self.owner).get(self.url).json()['family']
        self.assertEqual([(m['kind'], m['name'], m['ssn']['masked']) for m in f], [('dependent', 'Aarav Rao', '•••-••-7654'), ('spouse', 'Priya Rao', '•••-••-3456')])
        self.assertNotIn('900', str(f).replace('1990', ''))
        self.assertEqual(self.as_(self.owner).post(self.fam, {'kind': 'spouse', 'name': 'Second'}, format='json').status_code, 400)  # one spouse only

    def test_a_full_family_ssn_needs_the_reveal_right_and_a_reason_and_is_logged(self):
        self.as_(self.owner).post(self.fam, {'kind': 'spouse', 'name': 'Priya Rao', 'ssn': SPOUSE_SSN}, format='json')
        m = FamilyMember.objects.get()
        body = {'field': 'family_ssn', 'member': m.pk, 'reason': 'matching the W-2'}
        self.assertEqual(self.as_(self.billing).post(self.url + '/reveal', body, format='json').status_code, 403)  # Billing sees last 4 only
        self.assertEqual(self.as_(self.owner).post(self.url + '/reveal', dict(body, reason=''), format='json').status_code, 400)
        r = self.as_(self.owner).post(self.url + '/reveal', body, format='json')
        self.assertEqual((r.status_code, r.json()['value']), (200, SPOUSE_SSN))
        e = AuditEntry.objects.filter(action='ssn.reveal').latest('at')
        self.assertIn('matching the W-2', e.record)
        self.assertNotIn('900-12', e.record)

    def test_who_may_change_family_details(self):
        self.assertEqual(self.as_(self.anita).post(self.fam, {'kind': 'spouse', 'name': 'X Y'}, format='json').status_code, 403)
        self.assertEqual(self.as_(self.billing).post(self.fam, {'kind': 'spouse', 'name': 'Priya Rao', 'ssn': SPOUSE_SSN}, format='json').status_code, 200)
        i = self.as_(self.billing).get(self.url).json()['family'][0]
        self.assertEqual(i['ssn']['masked'], '•••-••-3456')
        self.assertEqual(self.as_(self.dev).get(self.url).status_code, 404)  # another agent cannot even see the lead

    def test_a_member_can_be_changed_and_removed_and_it_is_audited_without_values(self):
        self.as_(self.owner).post(self.fam, {'kind': 'dependent', 'name': 'Aarav Rao', 'ssn': KID_SSN}, format='json')
        m = FamilyMember.objects.get()
        r = self.as_(self.owner).put(f'{self.fam}/{m.pk}', {'name': 'Aarav R. Rao', 'dob': '2018-09-01'}, format='json')
        self.assertEqual(r.status_code, 200)
        m.refresh_from_db()
        self.assertEqual((m.name, m.ssn_last4, str(m.dob)), ('Aarav R. Rao', '7654', '2018-09-01'))  # the SSN stays when none is sent
        self.assertEqual(self.as_(self.owner).put(f'{self.fam}/{m.pk}', {'ssn': '123'}, format='json').status_code, 400)
        self.assertEqual(self.as_(self.owner).delete(f'{self.fam}/{m.pk}').status_code, 200)
        self.assertFalse(FamilyMember.objects.exists())
        for e in AuditEntry.objects.filter(action='data.family'):
            self.assertNotIn('Aarav', e.record + e.event)
        self.assertEqual(AuditEntry.objects.filter(action='data.family').count(), 3)

    def test_bad_family_input_is_refused(self):
        for body in ({'kind': 'cousin', 'name': 'Ab Cd'}, {'kind': 'spouse', 'name': 'A'}, {'kind': 'spouse', 'name': 'Ab Cd', 'dob': '2999-01-01'},
                     {'kind': 'spouse', 'name': 'Ab Cd', 'dob': 'tomorrow'}, {'kind': 'spouse', 'name': 'Ab Cd', 'ssn': '000-00-0000'}):
            self.assertEqual(self.as_(self.owner).post(self.fam, body, format='json').status_code, 400, body)
        self.assertFalse(FamilyMember.objects.exists())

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
