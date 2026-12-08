import hashlib
import hmac
import json
import time

from django.test import Client, override_settings

from audit.models import AuditEntry
from leads.models import Lead
from leads.test_api import LeadApiTestCase

from .models import ClientMessage, StrayMessage

SECRET = 'whsec_test_secret'
ON = override_settings(INVYTRA_WEBHOOK_SECRET=SECRET)


def message(direction='in', phone='19990001111', text='Hello', wamid='wamid.A1', **over):
    base = {'id': 'cm_' + wamid, 'wamid': wamid, 'direction': direction, 'type': 'text', 'contactPhone': phone, 'text': text,
            'template': None, 'media': None, 'status': 'received' if direction == 'in' else 'sent', 'error': None, 'source': None,
            'contact': {'id': 'c1', 'name': 'Ravi Kumar'}, 'timestamps': {'created': '2026-11-27T10:15:00.000Z'}}
    base.update(over)
    return base


def event(kind, data, event_id='evt_1'):
    return {'id': event_id, 'event': kind, 'createdAt': '2026-11-27T10:15:01.000Z', 'workspaceId': 'w1', 'data': data}


def sign(raw, secret=SECRET, stamp=None):
    stamp = str(int(stamp if stamp is not None else time.time()))
    return f't={stamp},v1=' + hmac.new(secret.encode(), stamp.encode() + b'.' + raw, hashlib.sha256).hexdigest()


class InvytraWebhookTestCase(LeadApiTestCase):
    url = '/api/webhooks/invytra'

    def setUp(self):
        super().setUp()
        self.phone = '1' + self.lead_a.phone_key  # as WhatsApp writes it, with the country code

    def post(self, data, signature=True, secret=SECRET, raw=None, stamp=None):
        raw = raw if raw is not None else json.dumps(data).encode()
        headers = {'HTTP_INVYTRA_SIGNATURE': sign(raw, secret, stamp)} if signature else {}
        return Client().post(self.url, raw, content_type='application/json', **headers)

    def received(self, text='Hello', wamid='wamid.A1', **over):
        return self.post(event('whatsapp.message.received', message('in', self.phone, text, wamid, **over)))


class GateTests(InvytraWebhookTestCase):
    def test_off_until_the_secret_is_set(self):
        self.assertEqual(self.post(event('whatsapp.message.received', message())).status_code, 404)

    @ON
    def test_unsigned_wrongly_signed_or_old_calls_are_refused_and_nothing_is_saved(self):
        data = event('whatsapp.message.received', message('in', self.phone))
        self.assertEqual(self.post(data, signature=False).status_code, 403)
        self.assertEqual(self.post(data, secret='other').status_code, 403)
        self.assertEqual(self.post(data, stamp=time.time() - 3600).status_code, 403)
        self.assertEqual(ClientMessage.objects.count() + StrayMessage.objects.count(), 0)

    @ON
    def test_bad_bodies_are_answered_calmly(self):
        self.assertEqual(self.post(None, raw=b'not json').status_code, 400)
        self.assertEqual(self.post(None, raw=b'[1,2]').status_code, 400)
        self.assertEqual(self.post({'event': 'something.new', 'data': 'x'}).status_code, 200)
        self.assertEqual(self.post({'event': 'whatsapp.message.received', 'data': {}}).status_code, 200)

    @ON
    def test_only_post_is_accepted(self):
        self.assertEqual(Client().get(self.url).status_code, 405)


@ON
class ReceivedTests(InvytraWebhookTestCase):
    def test_a_message_from_a_known_number_lands_on_the_lead(self):
        self.assertEqual(self.received('When will my return be filed?').status_code, 200)
        m = ClientMessage.objects.get()
        self.assertEqual((m.lead, m.channel, m.direction, m.body, m.delivery, m.seen, m.external_id),
                         (self.lead_a, 'whatsapp', 'in', 'When will my return be filed?', 'received', False, 'wamid.A1'))
        self.assertEqual(m.at.isoformat()[:19], '2026-11-27T10:15:00')

    def test_an_unknown_number_is_kept_apart_with_the_profile_name(self):
        r = self.post(event('whatsapp.message.received', message('in', '19990009999', 'Hi, is this Taxpolis?', 'wamid.U1')))
        self.assertEqual(r.status_code, 200)
        s = StrayMessage.objects.get()
        self.assertEqual((s.body, s.profile_name, s.phone), ('Hi, is this Taxpolis?', 'Ravi Kumar', '19990009999'))
        self.assertEqual(ClientMessage.objects.count(), 0)

    def test_the_same_event_twice_saves_once(self):
        self.received(wamid='wamid.R1')
        self.received(wamid='wamid.R1')
        self.assertEqual(ClientMessage.objects.count(), 1)

    def test_a_photo_or_file_is_shown_as_a_note_not_lost(self):
        self.received(text=None, type='image', wamid='wamid.IMG')
        self.assertIn('image received', ClientMessage.objects.get().body)

    def test_stop_switches_whatsapp_off_and_is_audited(self):
        Lead.objects.filter(pk=self.lead_a.pk).update(consent_whatsapp=True)
        self.received('STOP', wamid='wamid.S1')
        self.lead_a.refresh_from_db()
        self.assertFalse(self.lead_a.consent_whatsapp)
        self.assertTrue(AuditEntry.objects.filter(action='whatsapp.optout').exists())
        self.assertEqual(ClientMessage.objects.get().body, 'STOP')  # still kept as proof

    def test_an_ordinary_sentence_with_stop_in_it_changes_nothing(self):
        Lead.objects.filter(pk=self.lead_a.pk).update(consent_whatsapp=True)
        self.received('Please do not stop the filing', wamid='wamid.S2')
        self.lead_a.refresh_from_db()
        self.assertTrue(self.lead_a.consent_whatsapp)


@ON
class SentAndStatusTests(InvytraWebhookTestCase):
    def sent(self, **over):
        return self.post(event('whatsapp.message.sent', message('out', self.phone, 'We have your documents.', 'wamid.O1', **dict({'source': 'INBOX'}, **over))))

    def test_a_message_sent_from_invytras_inbox_joins_the_timeline_once(self):
        self.sent()
        self.sent()
        m = ClientMessage.objects.get()
        self.assertEqual((m.direction, m.body, m.delivery, m.seen, m.external_id), ('out', 'We have your documents.', 'sent', True, 'wamid.O1'))

    def test_messages_sent_through_the_api_are_left_to_our_own_sending(self):
        self.sent(source='API')
        self.assertEqual(ClientMessage.objects.count(), 0)

    def test_a_failed_status_marks_the_message_with_the_reason(self):
        self.sent()
        r = self.post(event('whatsapp.message.status', message('out', self.phone, 'We have your documents.', 'wamid.O1', status='failed',
                                                                error={'message': 'Number is not on WhatsApp'}), 'evt_2'))
        self.assertEqual(r.status_code, 200)
        m = ClientMessage.objects.get()
        self.assertEqual((m.delivery, m.error), ('failed', 'Number is not on WhatsApp'))

    def test_delivered_and_read_change_nothing_and_an_unknown_message_is_ignored(self):
        self.sent()
        for status in ('delivered', 'read'):
            self.post(event('whatsapp.message.status', message('out', self.phone, wamid='wamid.O1', status=status), 'evt_' + status))
        self.post(event('whatsapp.message.status', message('out', self.phone, wamid='wamid.NOPE', status='failed'), 'evt_x'))
        self.assertEqual(ClientMessage.objects.get().delivery, 'sent')


@ON
class UnsubscribedTests(InvytraWebhookTestCase):
    def test_an_unsubscribe_with_a_phone_switches_whatsapp_off(self):
        Lead.objects.filter(pk=self.lead_a.pk).update(consent_whatsapp=True)
        r = self.post(event('lead.unsubscribed', {'phone': self.phone, 'channel': 'whatsapp'}))
        self.assertEqual(r.status_code, 200)
        self.lead_a.refresh_from_db()
        self.assertFalse(self.lead_a.consent_whatsapp)
        self.assertEqual(AuditEntry.objects.filter(action='whatsapp.optout').count(), 1)
        self.post(event('lead.unsubscribed', {'phone': self.phone}, 'evt_again'))
        self.assertEqual(AuditEntry.objects.filter(action='whatsapp.optout').count(), 1)  # repeating adds nothing

    def test_an_email_unsubscribe_does_not_touch_whatsapp(self):
        Lead.objects.filter(pk=self.lead_a.pk).update(consent_whatsapp=True)
        self.post(event('lead.unsubscribed', {'email': 'someone@example.com'}))
        self.lead_a.refresh_from_db()
        self.assertTrue(self.lead_a.consent_whatsapp)
