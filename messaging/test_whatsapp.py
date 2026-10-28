import hashlib
import hmac
import json

from django.test import Client, override_settings

from accounts.models import RolePermissions
from audit.models import AuditEntry
from leads.test_api import LeadApiTestCase

from .models import ClientMessage, StrayMessage

SECRET, TOKEN = 'test-app-secret', 'test-verify-token'
ON = override_settings(WHATSAPP_APP_SECRET=SECRET, WHATSAPP_VERIFY_TOKEN=TOKEN)


def payload(*messages, contacts=None):
    """A notification in Meta's documented format."""
    return {'object': 'whatsapp_business_account', 'entry': [{'id': '1', 'changes': [{'field': 'messages', 'value': {
        'messaging_product': 'whatsapp', 'metadata': {'phone_number_id': '2'},
        'contacts': contacts or [], 'messages': list(messages)}}]}]}


def text(sender, body, mid, ts='1749416383'):
    return {'from': sender, 'id': mid, 'timestamp': ts, 'type': 'text', 'text': {'body': body}}


def sign(raw, secret=SECRET):
    return 'sha256=' + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()


class WebhookTestCase(LeadApiTestCase):
    url = '/api/webhooks/whatsapp'

    def post(self, data, signature=True, secret=SECRET, raw=None):
        raw = raw if raw is not None else json.dumps(data).encode()
        headers = {'HTTP_X_HUB_SIGNATURE_256': sign(raw, secret)} if signature else {}
        return Client().post(self.url, raw, content_type='application/json', **headers)


class VerificationTests(WebhookTestCase):
    def test_off_until_configured(self):
        self.assertEqual(Client().get(self.url, {'hub.mode': 'subscribe', 'hub.verify_token': TOKEN, 'hub.challenge': '1'}).status_code, 404)
        self.assertEqual(self.post(payload()).status_code, 404)

    @ON
    def test_meta_handshake(self):
        r = Client().get(self.url, {'hub.mode': 'subscribe', 'hub.verify_token': TOKEN, 'hub.challenge': '123456'})
        self.assertEqual((r.status_code, r.content), (200, b'123456'))
        for params in ({'hub.mode': 'subscribe', 'hub.verify_token': 'wrong', 'hub.challenge': '1'}, {'hub.mode': 'subscribe', 'hub.challenge': '1'},
                       {'hub.mode': 'unsubscribe', 'hub.verify_token': TOKEN, 'hub.challenge': '1'}):
            self.assertEqual(Client().get(self.url, params).status_code, 403, params)


@ON
class ReceivingTests(WebhookTestCase):
    def test_message_from_a_known_number_lands_on_the_lead(self):
        r = self.post(payload(text('17035550101', 'Hi, when will my return be filed?', 'wamid.1')))
        self.assertEqual(r.status_code, 200)
        m = ClientMessage.objects.get()
        self.assertEqual((m.lead_id, m.channel, m.direction, m.seen, m.delivery, m.external_id), (self.lead_a.pk, 'whatsapp', 'in', False, 'received', 'wamid.1'))
        self.assertEqual(m.at.year, 2025)  # the provider's timestamp is used
        self.assertFalse(StrayMessage.objects.exists())

    def test_unknown_number_is_kept_apart_with_its_profile_name(self):
        self.post(payload(text('16505551234', 'Do you file for F1 students?', 'wamid.2'),
                          contacts=[{'wa_id': '16505551234', 'profile': {'name': 'Rahul Verma'}}]))
        s = StrayMessage.objects.get()
        self.assertEqual((s.phone, s.phone_key, s.profile_name, s.seen), ('16505551234', '6505551234', 'Rahul Verma', False))
        self.assertFalse(ClientMessage.objects.exists())

    def test_a_retry_is_not_saved_twice(self):
        data = payload(text('17035550101', 'Hello', 'wamid.3'), text('16505551234', 'Hi', 'wamid.4'))
        self.post(data)
        self.post(data)
        self.assertEqual((ClientMessage.objects.count(), StrayMessage.objects.count()), (1, 1))

    def test_other_message_types_get_a_placeholder_and_receipts_are_ignored(self):
        self.post(payload({'from': '17035550101', 'id': 'wamid.5', 'timestamp': '1749416383', 'type': 'image', 'image': {'id': 'x'}}))
        self.assertIn('image received', ClientMessage.objects.get().body)
        receipt = {'object': 'whatsapp_business_account', 'entry': [{'changes': [{'field': 'messages', 'value': {'statuses': [{'id': 'wamid.5', 'status': 'read'}]}}]}]}
        self.assertEqual(self.post(receipt).status_code, 200)
        self.assertEqual(ClientMessage.objects.count(), 1)

    def test_bad_signatures_are_refused_and_nothing_is_saved(self):
        data = payload(text('17035550101', 'Hello', 'wamid.6'))
        self.assertEqual(self.post(data, signature=False).status_code, 403)
        self.assertEqual(self.post(data, secret='someone-elses-secret').status_code, 403)
        raw = json.dumps(data).encode()
        tampered = Client().post(self.url, raw.replace(b'Hello', b'Hexxo'), content_type='application/json', HTTP_X_HUB_SIGNATURE_256=sign(raw))
        self.assertEqual(tampered.status_code, 403)
        not_prefixed = Client().post(self.url, raw, content_type='application/json', HTTP_X_HUB_SIGNATURE_256=sign(raw)[7:])
        self.assertEqual(not_prefixed.status_code, 403)
        self.assertFalse(ClientMessage.objects.exists() or StrayMessage.objects.exists())

    def test_bad_bodies_with_a_good_signature(self):
        self.assertEqual(self.post(None, raw=b'not json').status_code, 400)
        self.assertEqual(self.post({'object': 'page', 'entry': []}).status_code, 400)
        self.assertEqual(self.post([1, 2]).status_code, 400)
        self.assertEqual(self.post(payload(text('', 'no sender', 'wamid.7'))).status_code, 200)
        self.assertFalse(ClientMessage.objects.exists() or StrayMessage.objects.exists())

    def test_oversized_bodies_are_refused(self):
        raw = b'{"x": "' + b'a' * 1_100_000 + b'"}'
        self.assertEqual(self.post(None, raw=raw).status_code, 413)

    def test_sign_in_is_not_needed_but_the_secret_is(self):
        self.assertEqual(Client().post(self.url, b'{}', content_type='application/json').status_code, 403)


class InboxTestCase(WebhookTestCase):
    def setUp(self):
        super().setUp()
        with override_settings(WHATSAPP_APP_SECRET=SECRET, WHATSAPP_VERIFY_TOKEN=TOKEN):
            self.post(payload(text('17035550101', 'Can you send pricing?', 'wamid.a1', '1749416000'), text('17035550101', 'Thanks!', 'wamid.a2', '1749416100'),
                              text('16505551234', 'Do you file for F1 students?', 'wamid.u1', '1749416200'),
                              contacts=[{'wa_id': '16505551234', 'profile': {'name': 'Rahul Verma'}}]))
        # an outgoing message on another lead (as if sent earlier), answered, so it does not need a reply
        ClientMessage.objects.create(lead=self.lead_d, channel='whatsapp', direction='in', body='Hello', seen=True)
        ClientMessage.objects.create(lead=self.lead_d, channel='whatsapp', direction='out', body='Hi Varun', by=self.support)

    def inbox(self, who, **params):
        return self.as_(who).get('/api/whatsapp/inbox', params)


class InboxTests(InboxTestCase):
    def test_support_sees_client_threads_and_unknown_numbers(self):
        d = self.inbox(self.support).json()
        by = {t['key']: t for t in d['threads']}
        self.assertEqual(set(by), {'L:' + self.lead_a.lead_id, 'L:' + self.lead_d.lead_id, 'U:6505551234'})
        a = by['L:' + self.lead_a.lead_id]
        self.assertEqual((a['name'], a['unseen'], a['needs_reply'], a['last']['text']), ('Imran Das', 2, True, 'Thanks!'))
        self.assertFalse(by['L:' + self.lead_d.lead_id]['needs_reply'])
        u = by['U:6505551234']
        self.assertEqual((u['name'], u['lead_id'], u['unseen'], u['phone']), ('Rahul Verma', None, 1, '+16505551234'))
        self.assertEqual(d['counts'], {'all': 3, 'needs_reply': 2, 'unknown': 1})
        self.assertEqual((d['connected'], d['webhook_ready'], d['can_simulate']), (False, False, False))

    def test_newest_first_filters_and_search(self):
        keys = lambda **p: [t['key'] for t in self.inbox(self.support, **p).json()['threads']]
        self.assertEqual(keys(filter='unknown'), ['U:6505551234'])
        self.assertEqual(set(keys(filter='needs_reply')), {'L:' + self.lead_a.lead_id, 'U:6505551234'})
        self.assertEqual(keys(q='rahul'), ['U:6505551234'])
        self.assertEqual(keys(q='varun'), ['L:' + self.lead_d.lead_id])
        self.assertEqual(keys(q='0101'), ['L:' + self.lead_a.lead_id])

    def test_who_can_open_the_inbox(self):
        for who in (self.anita, self.process, self.cpa, self.compliance):
            self.assertEqual(self.inbox(who).status_code, 403, who.role)
        self.assertEqual(self.inbox(self.owner).status_code, 200)
        RolePermissions.objects.create(role='process', changes={'mod.support': True})
        self.assertEqual(self.inbox(self.process).status_code, 200)

    def test_an_agent_given_the_module_sees_only_their_own_clients(self):
        RolePermissions.objects.create(role='caller', changes={'mod.support': True})
        keys = [t['key'] for t in self.inbox(self.anita).json()['threads'] if t['lead_id']]
        self.assertEqual(keys, ['L:' + self.lead_a.lead_id])

    def test_conversations_screen_shows_the_same_messages(self):
        row = next(c for c in self.as_(self.owner).get('/api/conversations').json()['conversations'] if c['lead_id'] == self.lead_a.lead_id)
        self.assertEqual((row['unseen'], row['last']['channel']), (2, 'whatsapp'))

    def test_needs_sign_in_and_two_factor(self):
        self.client.credentials()
        self.assertEqual(self.client.get('/api/whatsapp/inbox').status_code, 401)
        self.assertEqual(self.inbox_aal1().status_code, 403)

    def inbox_aal1(self):
        return self.as_(self.support, aal='aal1').get('/api/whatsapp/inbox')


class StrayTests(InboxTestCase):
    def test_reading_an_unknown_thread(self):
        d = self.as_(self.support).get('/api/whatsapp/strays/6505551234').json()
        self.assertEqual((d['name'], d['phone'], [m['body'] for m in d['messages']]), ('Rahul Verma', '+16505551234', ['Do you file for F1 students?']))
        self.assertEqual(self.as_(self.support).post('/api/whatsapp/strays/6505551234').status_code, 204)
        self.assertTrue(StrayMessage.objects.get().seen)
        self.assertEqual(self.as_(self.support).get('/api/whatsapp/strays/0000000000').status_code, 404)

    def test_linking_moves_the_messages_onto_the_lead(self):
        r = self.as_(self.support).post('/api/whatsapp/strays/6505551234/link', {'lead_id': self.lead_d.lead_id}, format='json')
        self.assertEqual((r.status_code, r.json()['moved']), (200, 1))
        self.assertFalse(StrayMessage.objects.exists())
        moved = ClientMessage.objects.filter(lead=self.lead_d, body__startswith='Do you file').get()
        self.assertEqual((moved.direction, moved.channel, moved.seen, moved.external_id), ('in', 'whatsapp', False, 'wamid.u1'))
        entry = AuditEntry.objects.get(action='whatsapp.link')
        self.assertIn(self.lead_d.lead_id, entry.record)
        self.assertNotIn('6505551234', entry.record)  # only the last four digits are logged
        self.assertEqual(self.as_(self.support).post('/api/whatsapp/strays/6505551234/link', {'lead_id': self.lead_d.lead_id}, format='json').status_code, 400)

    def test_linking_to_a_missing_lead_or_without_rights(self):
        self.assertEqual(self.as_(self.support).post('/api/whatsapp/strays/6505551234/link', {'lead_id': 'NOPE-1'}, format='json').status_code, 400)
        self.assertEqual(self.as_(self.anita).post('/api/whatsapp/strays/6505551234/link', {'lead_id': self.lead_a.lead_id}, format='json').status_code, 403)
        RolePermissions.objects.create(role='caller', changes={'mod.support': True})
        r = self.as_(self.anita).post('/api/whatsapp/strays/6505551234/link', {'lead_id': self.lead_d.lead_id}, format='json')  # not her lead
        self.assertEqual(r.status_code, 403)
        self.assertEqual(StrayMessage.objects.count(), 1)


class SimulateTests(InboxTestCase):
    body = {'phone': '16505559999', 'body': 'Test hello', 'name': 'Test Person'}

    def test_not_available_outside_development(self):
        self.assertEqual(self.as_(self.owner).post('/api/whatsapp/simulate', self.body, format='json').status_code, 404)

    @override_settings(DEBUG=True)
    def test_owner_only_and_logged_as_a_test(self):
        self.assertEqual(self.as_(self.support).post('/api/whatsapp/simulate', self.body, format='json').status_code, 404)
        r = self.as_(self.owner).post('/api/whatsapp/simulate', self.body, format='json')
        self.assertEqual((r.status_code, r.json()['result']), (201, 'unknown'))
        self.assertTrue(StrayMessage.objects.filter(phone='16505559999').exists())
        self.assertTrue(AuditEntry.objects.filter(action='whatsapp.simulate', result='alert').exists())
        self.assertTrue(self.as_(self.owner).get('/api/whatsapp/inbox').json()['can_simulate'])
        known = self.as_(self.owner).post('/api/whatsapp/simulate', {'phone': '+1 (703) 555-0101', 'body': 'Hi again'}, format='json')
        self.assertEqual(known.json()['result'], 'lead')
