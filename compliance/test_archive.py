from audit.models import AuditEntry
from chat.models import Channel, Member, Message
from leads.test_api import LeadApiTestCase
from messaging.models import ClientMessage


class ArchiveTests(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        ClientMessage.objects.create(lead=self.lead_a, channel='whatsapp', direction='out', body='We guarantee a refund', by=self.anita)
        ClientMessage.objects.create(lead=self.lead_a, channel='whatsapp', direction='in', body='Thanks, call me later')
        ch = Channel.objects.create(kind='dm', dm_key='a-b')
        Member.objects.create(channel=ch, profile=self.anita)
        Member.objects.create(channel=ch, profile=self.dev)
        Message.objects.create(channel=ch, by=self.anita, text='lunch at one? also guarantee nothing')

    def get(self, who, **params):
        return self.as_(who).get('/api/compliance/archive', params)

    def test_searches_clients_and_chats(self):
        d = self.get(self.compliance, q='guarantee').json()
        self.assertEqual(sorted(i['source'] for i in d['items']), ['chat', 'client'])
        chat = next(i for i in d['items'] if i['source'] == 'chat')
        self.assertEqual(chat['client'], 'Anita K. & Dev S.')
        client = next(i for i in d['items'] if i['source'] == 'client')
        self.assertIn('Guaranteed refund promise', client['alerts'])
        self.assertEqual(len(self.get(self.compliance).json()['items']), 3)

    def test_scope_limits_and_inbound_names_the_client(self):
        d = self.get(self.compliance, scope='client').json()
        self.assertEqual({i['source'] for i in d['items']}, {'client'})
        self.assertIn('Imran Das', {i['who'] for i in d['items']})

    def test_chat_access_is_audited_but_client_only_is_not(self):
        self.get(self.compliance, scope='client')
        self.assertFalse(AuditEntry.objects.filter(action='compliance.archive.chat').exists())
        self.get(self.compliance, scope='chat')
        self.get(self.owner)
        self.assertEqual(AuditEntry.objects.filter(action='compliance.archive.chat').count(), 2)

    def test_others_refused(self):
        for who in (self.anita, self.support, self.cpa):
            self.assertEqual(self.get(who).status_code, 403)
        self.assertFalse(AuditEntry.objects.filter(action='compliance.archive.chat').exists())
