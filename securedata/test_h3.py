from accounts.models import Role
from leads.test_api import LeadApiTestCase


SSN = '123-45-6789'
ACCOUNT = '000123456789'
ROUTING = '021000021'


class BankVisibilityTests(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        self.billing = self.person(Role.BILLING, 'Bina B.')
        self.url = f'/api/leads/{self.lead_a.lead_id}/protected'
        self.as_(self.owner).put(self.url, {'ssn': SSN, 'bank_name': 'Chase', 'bank_routing': ROUTING, 'bank_account': ACCOUNT}, format='json')

    def roles(self, role, changes):
        return self.as_(self.owner).put(f'/api/admin/roles/{role}', {'changes': changes}, format='json')

    def info(self, who):
        return self.as_(who).get(self.url).json()

    def test_by_default_billing_and_agents_see_only_the_last_four(self):
        for who, may_add in ((self.billing, True), (self.anita, False)):  # Billing may add details (the client agreed), the agent may not
            i = self.info(who)
            self.assertEqual((i['ssn']['masked'], i['bank']['masked'], i['can_reveal'], i['can_edit']), ('•••-••-6789', '••••6789', False, may_add), who.role)
        self.assertEqual(self.as_(self.billing).post(self.url + '/reveal', {'field': 'ssn', 'reason': 'x'}, format='json').status_code, 403)

    def test_turning_the_switch_on_shows_full_details_to_billing_at_once(self):
        self.assertEqual(self.roles('billing', {'data.ssn': True}).status_code, 200)
        self.assertTrue(self.info(self.billing)['can_reveal'])
        r = self.as_(self.billing).post(self.url + '/reveal', {'field': 'bank_account', 'reason': 'confirming with the client'}, format='json')
        self.assertEqual((r.status_code, r.json()['value']), (200, ACCOUNT))
        self.assertEqual(self.info(self.billing)['can_edit'], True)  # Billing may enter details by default; seeing in full is its own switch
        self.roles('billing', {'data.ssn': False})
        self.assertFalse(self.info(self.billing)['can_reveal'])
        self.assertEqual(self.as_(self.billing).post(self.url + '/reveal', {'field': 'ssn', 'reason': 'x'}, format='json').status_code, 403)

    def test_editing_is_its_own_switch(self):
        body = {'bank_name': 'Wells'}
        i = self.info(self.billing)  # shipped: Billing may add details but sees only the last 4 digits
        self.assertEqual((i['can_edit'], i['can_reveal']), (True, False))
        self.assertEqual(self.as_(self.billing).put(self.url, body, format='json').status_code, 200)
        self.roles('billing', {'data.ssnEdit': False})
        self.assertEqual(self.as_(self.billing).put(self.url, body, format='json').status_code, 403)
        self.roles('billing', {'data.ssnEdit': True})
        self.assertEqual(self.as_(self.billing).put(self.url, body, format='json').status_code, 200)
        self.assertTrue(self.info(self.billing)['can_edit'])
        self.assertFalse(self.info(self.billing)['can_reveal'])

    def test_agents_can_be_given_the_view_for_their_own_clients_only(self):
        self.roles('caller', {'data.ssn': True})
        self.assertTrue(self.info(self.anita)['can_reveal'])
        self.assertEqual(self.as_(self.anita).get(f'/api/leads/{self.lead_d.lead_id}/protected').status_code, 404)

    def test_the_owner_and_shipped_roles_keep_their_defaults(self):
        for who in (self.owner, self.process, self.cpa):
            if who is self.cpa:
                continue  # the CPA reaches details through their own case
            i = self.info(who)
            self.assertTrue(i['can_reveal'] and i['can_edit'], who.role)
