from billing.models import Referral
from cases.models import Case

from accounts.models import RolePermissions, Role
from audit.models import AuditEntry
from work.models import Notification

from .models import Lead, LeadSource
from .test_api import LeadApiTestCase


class LeadIdSearchTests(LeadApiTestCase):
    def test_pasted_lead_ids_and_prefixes_find_leads(self):
        web = Lead.objects.create(name='Web Person', phone='3125550111', source=LeadSource.objects.get(prefix='WEB'))
        ids = lambda q: self.ids(self.as_(self.owner).get('/api/leads', {'q': q}))
        self.assertEqual(ids(f'{self.lead_a.lead_id}, {web.lead_id}'), {self.lead_a.lead_id, web.lead_id})
        self.assertEqual(ids(f'{self.lead_a.lead_id.lower()};{self.lead_d.lead_id}'), {self.lead_a.lead_id, self.lead_d.lead_id})
        self.assertEqual(ids('WEB-'), {web.lead_id})  # a prefix
        self.assertEqual(ids(self.lead_a.lead_id[:-1]), set())  # a half-typed number is not a whole ID
        self.assertEqual(ids('imran'), {self.lead_a.lead_id})  # ordinary search still works

    def test_the_agent_still_only_sees_their_own(self):
        r = self.as_(self.anita).get('/api/leads', {'q': f'{self.lead_a.lead_id}, {self.lead_d.lead_id}'})
        self.assertEqual(self.ids(r), {self.lead_a.lead_id})


class ReferredFriendTests(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        self.billing = self.person(Role.BILLING, 'Bill')
        self.client_lead = Lead.objects.create(name='Ravi Kumar', phone='2145550177', email='ravi@x.com', source=self.mt, owner=self.dev)
        self.ravi = Case.objects.create(case_id='TX-9500', lead=self.client_lead, agent=self.dev, ref_code='REF9500', file_no='TP-0900', status='closed')

    def add(self, who, **extra):
        body = {'referrer': 'TX-9500', 'name': 'Meena Rao', 'phone': '+1 (469) 555-0166', 'via': 'WhatsApp', **extra}
        return self.as_(who).post('/api/leads/referred', body, format='json')

    def test_an_agent_adds_a_friend_and_keeps_the_lead(self):
        r = self.add(self.anita, email='meena@x.com', notes='call after 6')
        self.assertEqual(r.status_code, 201, r.content)
        lead = Lead.objects.get(name='Meena Rao')
        self.assertEqual((lead.source.prefix, lead.owner), ('REF', self.anita))
        self.assertTrue(lead.lead_id.startswith('REF-'))
        self.assertEqual(Referral.objects.get(lead=lead).referrer, self.ravi)
        self.assertIn('referred by Ravi Kumar, received by whatsapp', lead.notes)
        self.assertTrue(lead.events.filter(text__contains='Referred by Ravi Kumar · added by Anita K. (WhatsApp)').exists())
        self.assertTrue(AuditEntry.objects.filter(action='lead.referred_add').exists())

    def test_billing_adds_one_for_the_clients_agent_and_support_too(self):
        self.assertEqual(self.add(self.billing).status_code, 201)
        self.assertEqual(Lead.objects.get(name='Meena Rao').owner, self.dev)  # the referrer's agent
        self.assertEqual(self.add(self.support, name='Other Friend', phone='9725550188').status_code, 201)

    def test_without_an_agent_the_owner_is_told(self):
        self.ravi.agent = None
        self.ravi.save()
        self.add(self.billing)
        self.assertTrue(Notification.objects.filter(recipient=self.owner, text__contains='needs an agent').exists())

    def test_the_owners_permission_switch_decides(self):
        for who in (self.process, self.compliance, self.cpa):
            self.assertEqual(self.add(who).status_code, 403, who.role)
        RolePermissions.objects.update_or_create(role=Role.CALLER, defaults={'changes': {'lead.refAdd': False}})
        self.assertEqual(self.add(self.anita).status_code, 403)
        self.assertEqual(self.add(self.owner).status_code, 201)

    def test_bad_input_and_duplicates_are_refused(self):
        self.assertEqual(self.add(self.anita, referrer='TX-0000').status_code, 400)
        self.assertEqual(self.add(self.anita, via='Telepathy').status_code, 400)
        self.assertEqual(self.add(self.anita, phone='123').status_code, 400)
        self.assertEqual(self.add(self.anita, phone='2145550177').status_code, 400)  # the client's own number
        self.assertEqual(self.add(self.anita, phone='+1 (703) 555-0101').status_code, 409)  # already a lead
        self.assertFalse(Referral.objects.exists())

    def test_referrer_search_gives_only_name_code_and_a_masked_number(self):
        self.assertEqual(self.as_(self.anita).get('/api/leads/referrers', {'q': 'ravi'}).json()['results'][0]['case_id'], 'TX-9500')
        self.assertEqual(self.as_(self.anita).get('/api/leads/referrers', {'q': 'ref9500'}).json()['results'][0]['name'], 'Ravi Kumar')
        self.assertEqual(self.as_(self.anita).get('/api/leads/referrers', {'q': 'r'}).json()['results'], [])
        self.assertEqual(self.as_(self.process).get('/api/leads/referrers', {'q': 'ravi'}).status_code, 403)
