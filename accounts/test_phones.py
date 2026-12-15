import json

from accounts import phones
from accounts.models import PhoneVisibility, Role
from audit.models import AuditEntry
from cases.models import Case
from leads.models import Lead
from leads.test_api import LeadApiTestCase


class PhoneVisibilityTests(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        self.lead_a.phone = '+1 (703) 555-0101'
        self.lead_a.save()
        self.case = Case.objects.create(case_id='TX-9700', lead=self.lead_a, agent=self.anita, ref_code='ph1', status='billing')

    def set_mode(self, role, mode):
        r = self.as_(self.owner).put('/api/admin/phone-visibility', {'role': role, 'mode': mode}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        return r

    def case_phone(self, who):
        return self.as_(who).get(f'/api/cases/{self.case.case_id}').json()['phone']

    def test_helper_modes(self):
        self.assertEqual(phones.mask('+1 (703) 555-0101', 'full'), '+1 (703) 555-0101')
        self.assertEqual(phones.mask('+1 (703) 555-0101', 'last4'), '••• ••• 0101')
        self.assertEqual(phones.mask('+1 (703) 555-0101', 'hidden'), 'Hidden')
        self.assertEqual(phones.mask('', 'hidden'), '')

    def test_shipped_defaults(self):
        d = self.as_(self.owner).get('/api/admin/phone-visibility').json()
        self.assertEqual({t['role']: t['mode'] for t in d['teams']}, {'caller': 'full', 'process': 'last4', 'cpa': 'last4', 'billing': 'full', 'support': 'full', 'compliance': 'full', 'hr': 'hidden'})
        self.assertEqual(next(t for t in d['teams'] if t['role'] == 'process')['example'], '••• ••• 0118')

    def test_the_case_api_masks_for_the_team_and_never_for_the_owner(self):
        self.assertEqual(self.case_phone(self.process), '••• ••• 0101')  # Process defaults to last four
        self.assertEqual(self.case_phone(self.owner), '+1 (703) 555-0101')
        self.set_mode('process', 'hidden')
        self.assertEqual(self.case_phone(self.process), 'Hidden')
        self.set_mode('process', 'full')
        self.assertEqual(self.case_phone(self.process), '+1 (703) 555-0101')

    def test_the_lead_list_and_page_mask_too(self):
        Case.objects.filter(pk=self.case.pk).update(status='link_shared')  # still being worked as a lead (a lead moved to Process leaves the list)
        self.set_mode('caller', 'last4')
        rows = self.as_(self.anita).get('/api/leads').json()['results']
        mine = next(r for r in rows if r['lead_id'] == self.lead_a.lead_id)
        self.assertEqual(mine['phone'], '••• ••• 0101')
        self.assertEqual(self.as_(self.anita).get(f'/api/leads/{self.lead_a.lead_id}').json()['phone'], '••• ••• 0101')
        self.assertNotIn('703', json.dumps(self.as_(self.anita).get('/api/leads').json()))

    def test_masked_people_cannot_find_a_lead_by_typing_its_number(self):
        Case.objects.filter(pk=self.case.pk).update(status='link_shared')  # still being worked as a lead (a lead moved to Process leaves the list)
        found = lambda who, q: [r['lead_id'] for r in self.as_(who).get('/api/leads?q=' + q).json()['results']]
        self.assertIn(self.lead_a.lead_id, found(self.anita, '5550101'))  # agents see full numbers by default
        self.set_mode('caller', 'last4')
        self.assertEqual(found(self.anita, '5550101'), [])  # a masked agent can't use the digits to find it
        self.assertIn(self.lead_a.lead_id, found(self.anita, 'Imran'))  # names still work
        self.assertIn(self.lead_a.lead_id, found(self.owner, '5550101'))

    def test_the_billing_call_list_follows_the_setting(self):
        from accounts.models import Profile
        billing = Profile.objects.create(email='kiran@ph.test', role=Role.BILLING, full_name='Kiran B.', status='active')
        get = lambda: self.as_(billing).get('/api/billing/dialer').json()['queue'][0]['phone']
        self.assertEqual(get(), '+1 (703) 555-0101')
        self.set_mode('billing', 'hidden')
        self.assertEqual(get(), 'Hidden')

    def test_one_persons_setting_does_not_leak_into_the_next_request(self):
        self.set_mode('process', 'hidden')
        self.assertEqual(self.case_phone(self.process), 'Hidden')
        self.assertEqual(self.case_phone(self.owner), '+1 (703) 555-0101')  # the next request is the Owner's
        self.assertEqual(self.case_phone(self.process), 'Hidden')
        self.assertTrue(phones.can_see_full())  # nothing is left behind after the request

    def test_bad_requests_and_permissions(self):
        put = lambda who, body: self.as_(who).put('/api/admin/phone-visibility', body, format='json')
        self.assertEqual(put(self.owner, {'role': 'owner', 'mode': 'hidden'}).status_code, 400)  # the Owner always sees it
        self.assertEqual(put(self.owner, {'role': 'caller', 'mode': 'secret'}).status_code, 400)
        self.assertEqual(put(self.owner, {'role': 'client', 'mode': 'hidden'}).status_code, 400)
        for who in (self.anita, self.process, self.compliance):
            self.assertEqual(put(who, {'role': 'caller', 'mode': 'hidden'}).status_code, 403)
            self.assertEqual(self.as_(who).get('/api/admin/phone-visibility').status_code, 403)
        self.assertFalse(PhoneVisibility.objects.exists())

    def test_every_change_is_in_the_audit_log(self):
        self.set_mode('cpa', 'hidden')
        e = AuditEntry.objects.get(action='admin.phone_visibility')
        self.assertIn('CPA team', e.event)
        self.assertIn('Hidden', e.event)


class PhoneCopyTests(LeadApiTestCase):
    """Agents may copy the numbers they call (by default); every other team may not until the Owner allows it."""

    def me(self, who):
        return self.as_(who).get('/api/me').json()['phone_copy']

    def test_defaults_and_the_owners_switch(self):
        self.assertEqual([self.me(w) for w in (self.owner, self.anita, self.support, self.process, self.cpa)], [True, True, False, False, False])
        d = self.as_(self.owner).get('/api/admin/phone-visibility').json()
        self.assertEqual({t['role']: t['copy'] for t in d['teams']}['caller'], True)
        r = self.as_(self.owner).put('/api/admin/phone-visibility', {'role': 'support', 'copy': True}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(self.me(self.support))
        self.assertEqual(next(t for t in r.json()['teams'] if t['role'] == 'support')['mode'], 'full')  # the number view is untouched
        self.as_(self.owner).put('/api/admin/phone-visibility', {'role': 'caller', 'copy': False}, format='json')
        self.assertFalse(self.me(self.anita))
        self.assertEqual(AuditEntry.objects.filter(action='admin.phone_copy').count(), 2)

    def test_changing_the_view_keeps_the_copy_choice_and_the_other_way_round(self):
        self.as_(self.owner).put('/api/admin/phone-visibility', {'role': 'process', 'copy': True}, format='json')
        self.as_(self.owner).put('/api/admin/phone-visibility', {'role': 'process', 'mode': 'last4'}, format='json')
        self.assertTrue(self.me(self.process))
        self.assertEqual(PhoneVisibility.objects.get(role='process').mode, 'last4')

    def test_only_the_owner_and_only_real_choices(self):
        self.assertEqual(self.as_(self.anita).put('/api/admin/phone-visibility', {'role': 'caller', 'copy': True}, format='json').status_code, 403)
        for body in ({'role': 'caller'}, {'role': 'nobody', 'copy': True}, {'role': 'caller', 'copy': 'yes'}, {'role': 'caller', 'mode': 'all'}):
            self.assertEqual(self.as_(self.owner).put('/api/admin/phone-visibility', body, format='json').status_code, 400, body)
