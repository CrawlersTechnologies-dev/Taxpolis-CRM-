from leads.models import Lead

from .models import ClientMessage
from .test_conversations import ALL_ON, ConversationTestCase


class BulkTests(ConversationTestCase):
    def setUp(self):
        super().setUp()
        self.anita.team_lead = True
        self.anita.save()
        self.lead_b = Lead.objects.create(name='No Email', phone='3125550188', source=self.mt, owner=self.anita)
        self.lead_c = Lead.objects.create(name='No Consent', phone='3125550199', email='nc@x.com', source=self.mt, owner=self.anita, consent_sms=False)

    def bulk(self, who, ids, **over):
        data = {'lead_ids': ids, 'channel': 'email', 'subject': 'Hi {{first_name}}', 'body': 'Dear {{first_name}}, from {{sender_name}}.', **over}
        return self.as_(who).post('/api/conversations/bulk', data, format='json')

    def test_a_team_lead_messages_many_and_each_client_is_checked(self):
        r = self.bulk(self.anita, [self.lead_a.lead_id, self.lead_b.lead_id, self.lead_c.lead_id])
        self.assertEqual(r.status_code, 200, r.content)
        d = r.json()
        self.assertEqual(d['sent'], 2)
        self.assertEqual([(s['lead_id'], 'no email' in s['reason']) for s in d['skipped']], [(self.lead_b.lead_id, True)])
        m = ClientMessage.objects.get(lead=self.lead_a)
        self.assertEqual((m.subject, m.body), ('Hi Imran', 'Dear Imran, from Anita K..'))  # placeholders filled for each client
        self.assertEqual(self.deliver.call_count, 2)

    def test_consent_and_do_not_call_are_respected(self):
        self.status.return_value = ALL_ON
        self.lead_a.status = 'dnc'
        self.lead_a.save()
        d = self.bulk(self.anita, [self.lead_a.lead_id, self.lead_c.lead_id], channel='sms', subject='', body='Hi').json()
        self.assertEqual(d['sent'], 0)
        self.assertEqual(len(d['skipped']), 2)
        self.assertTrue(any('sms consent' in s['reason'] for s in d['skipped']))

    def test_only_team_leads_and_the_owner(self):
        for who in (self.dev, self.support, self.process):
            self.assertEqual(self.bulk(who, [self.lead_a.lead_id]).status_code, 403, who.role)
        d = self.bulk(self.owner, [self.lead_a.lead_id, self.lead_d.lead_id]).json()  # the Owner sees every agent's leads; this one has no email
        self.assertEqual((d['sent'], d['skipped'][0]['lead_id']), (1, self.lead_d.lead_id))

    def test_a_team_lead_for_a_team_without_the_all_scope_is_refused(self):
        self.support.team_lead = True
        self.support.save()
        from accounts.models import RolePermissions
        RolePermissions.objects.update_or_create(role='support_lead', defaults={'changes': {'comm.scope': 'own'}})
        self.assertEqual(self.bulk(self.support, [self.lead_a.lead_id]).status_code, 403)

    def test_clients_you_cannot_see_are_skipped_and_limits_apply(self):
        self.anita.team_lead = False
        self.anita.save()
        self.dev.team_lead = True
        self.dev.save()
        d = self.bulk(self.dev, [self.lead_a.lead_id]).json()  # team lead agents see every lead (scope all)
        self.assertEqual(d['sent'], 1)
        self.assertEqual(self.bulk(self.owner, ['NOPE-1']).json()['skipped'][0]['reason'], 'Not found or not yours to message')
        self.assertEqual(self.bulk(self.owner, ['A-%d' % i for i in range(201)]).status_code, 400)
        for bad in ({'channel': 'pigeon'}, {'body': ''}, {'subject': ''}):
            self.assertEqual(self.bulk(self.owner, [self.lead_a.lead_id], **bad).status_code, 400, bad)
        self.assertEqual(self.as_(self.owner).post('/api/conversations/bulk', {'lead_ids': [], 'channel': 'email', 'body': 'x'}, format='json').status_code, 400)

    def test_sensitive_numbers_are_blocked_per_client(self):
        d = self.bulk(self.owner, [self.lead_a.lead_id], body='My SSN is 123-45-6789').json()
        self.assertEqual(d['sent'], 0)
        self.assertIn('SSN', d['skipped'][0]['reason'])

    def test_the_list_offers_message_all_only_to_those_allowed(self):
        self.assertTrue(self.as_(self.anita).get('/api/leads').json()['can']['message_all'])
        self.assertFalse(self.as_(self.dev).get('/api/leads').json()['can']['message_all'])
