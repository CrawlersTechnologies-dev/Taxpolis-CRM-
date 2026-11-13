import json
from unittest import mock

from django.test import override_settings

from audit.models import AuditEntry
from leads.models import Lead
from leads.test_api import LeadApiTestCase
from messaging.models import ClientMessage

from . import inbound, provider


@override_settings(TWILIO_MODE='fake', DEBUG=True)
class SmsTestCase(LeadApiTestCase):
    def sms(self, who, lead=None, body='Your documents are received.', **over):
        data = {'channel': 'sms', 'subject': '', 'body': body, **over}
        return self.as_(who).post(f'/api/conversations/{(lead or self.lead_a).lead_id}/send', data, format='json')

    def sim(self, who, body, lead=None):
        return self.as_(who).post('/api/telephony/simulate/sms', {'lead_id': (lead or self.lead_a).lead_id, 'body': body}, format='json')


class SendingTextsTests(SmsTestCase):
    def test_owner_sends_a_text_and_it_is_saved_as_simulated(self):
        r = self.sms(self.owner)
        self.assertEqual(r.status_code, 201, r.content)
        m = ClientMessage.objects.get()
        self.assertEqual((m.channel, m.direction, m.delivery), ('sms', 'out', 'sent'))
        self.assertTrue(m.external_id.startswith('SMfake'))

    def test_the_agent_texts_their_own_lead_only(self):
        self.assertEqual(self.sms(self.anita).status_code, 201)
        self.assertEqual(self.sms(self.anita, self.lead_d).status_code, 404)  # another agent's lead is not even visible

    def test_a_text_goes_to_the_alternate_number_too(self):
        Lead.objects.filter(pk=self.lead_a.pk).update(alt_phone='4155550177')
        self.lead_a.refresh_from_db()
        with mock.patch('telephony.provider.send_sms', wraps=provider.send_sms) as send:
            r = self.sms(self.owner, to='both')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual([c.args[0] for c in send.call_args_list], [self.lead_a.phone, '4155550177'])

    def test_the_text_is_audited_without_its_words(self):
        self.sms(self.owner, body='Private words here')
        entry = AuditEntry.objects.filter(action='message.send').latest('id')
        self.assertNotIn('Private words', entry.event + entry.record)

    def test_nothing_with_an_ssn_is_sent(self):
        self.assertEqual(self.sms(self.owner, body='Your SSN is 123-45-6789').status_code, 400)
        self.assertEqual(ClientMessage.objects.count(), 0)

    def test_a_provider_failure_is_saved_as_not_delivered_and_explained(self):
        with mock.patch('telephony.provider.send_sms', side_effect=provider.ProviderError('The number is unverified.')):
            r = self.sms(self.owner)
        self.assertEqual(r.status_code, 400)
        self.assertIn('unverified', json.dumps(r.json()))
        self.assertEqual(ClientMessage.objects.get().delivery, 'failed')

    @override_settings(TWILIO_MODE='off')
    def test_without_a_provider_texts_are_not_available(self):
        self.assertEqual(self.sms(self.owner).status_code, 400)


class RepliesAndStopTests(SmsTestCase):
    def test_a_reply_is_saved_on_the_clients_timeline_and_unread(self):
        r = self.sim(self.owner, 'I will upload today')
        self.assertEqual((r.status_code, r.json()['result']), (201, 'saved'))
        m = ClientMessage.objects.get()
        self.assertEqual((m.channel, m.direction, m.seen), ('sms', 'in', False))
        self.assertEqual(m.lead_id, self.lead_a.pk)

    def test_stop_switches_texts_off_and_the_next_text_is_refused(self):
        self.assertEqual(self.sim(self.owner, 'STOP').json()['result'], 'opted_out')
        self.lead_a.refresh_from_db()
        self.assertFalse(self.lead_a.consent_sms)
        r = self.sms(self.owner)
        self.assertEqual(r.status_code, 400)
        self.assertIn('replied stop', json.dumps(r.json()))
        self.assertEqual(ClientMessage.objects.filter(direction='out').count(), 0)
        self.assertTrue(AuditEntry.objects.filter(action='sms.optout').exists())

    def test_stop_in_any_case_or_with_punctuation_counts(self):
        for word in ('stop', ' Stop. ', 'STOP!'):
            Lead.objects.filter(pk=self.lead_a.pk).update(consent_sms=True)
            self.assertEqual(self.sim(self.owner, word).json()['result'], 'opted_out', word)

    def test_a_sentence_that_contains_stop_does_not_opt_out(self):
        self.assertEqual(self.sim(self.owner, 'Please do not stop the filing').json()['result'], 'saved')
        self.lead_a.refresh_from_db()
        self.assertTrue(self.lead_a.consent_sms)

    def test_start_switches_texts_back_on(self):
        self.sim(self.owner, 'STOP')
        self.assertEqual(self.sim(self.owner, 'START').json()['result'], 'opted_in')
        self.lead_a.refresh_from_db()
        self.assertTrue(self.lead_a.consent_sms)
        self.assertEqual(self.sms(self.owner).status_code, 201)

    def test_a_text_from_an_unknown_number_is_ignored_safely(self):
        self.assertEqual(inbound.receive('9995550000', 'hello'), ('unknown number', None))
        self.assertEqual(ClientMessage.objects.count(), 0)

    def test_a_reply_from_the_alternate_number_finds_the_same_client(self):
        Lead.objects.filter(pk=self.lead_a.pk).update(alt_phone='4155550177', alt_phone_key='4155550177')
        result, lead = inbound.receive('+1 415 555 0177', 'Hi from my other phone')
        self.assertEqual((result, lead.pk), ('saved', self.lead_a.pk))


class SimulatorIsLockedDownTests(SmsTestCase):
    def test_only_the_owner_can_use_it(self):
        for who in (self.anita, self.support, self.process):
            self.assertEqual(self.sim(who, 'hi').status_code, 404, who.role)

    @override_settings(TWILIO_MODE='live', TWILIO_ACCOUNT_SID='AC', TWILIO_API_KEY_SID='SK', TWILIO_API_KEY_SECRET='s', TWILIO_PHONE_NUMBER='+14155550123')
    def test_it_does_not_exist_in_live_mode(self):
        self.assertEqual(self.sim(self.owner, 'hi').status_code, 404)

    @override_settings(DEBUG=False)
    def test_it_does_not_exist_when_debug_is_off(self):
        self.assertEqual(self.sim(self.owner, 'hi').status_code, 404)

    def test_every_use_is_audited_as_a_test_tool(self):
        self.sim(self.owner, 'hi')
        self.assertTrue(AuditEntry.objects.filter(action='sms.simulate', result='alert').exists())
