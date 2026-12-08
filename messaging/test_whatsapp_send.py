from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import SimpleTestCase, override_settings
from django.utils import timezone

from audit.models import AuditEntry
from leads.models import Lead
from leads.test_api import LeadApiTestCase

from . import invytra, services, whatsapp_send
from .models import ClientMessage, MessageTemplate

ALL_ON = {c: {'connected': True, 'name': c, 'account': ''} for c in ('email', 'whatsapp', 'sms')}
APPROVED = [{'name': 'invoice_ready', 'language': 'en', 'category': 'utility', 'status': 'approved', 'headerMedia': None,
             'body': 'Hi {{1}}, your invoice of {{2}} is ready.'}]
OUR_BODY = 'Hi {{first_name}}, your invoice of {{invoice_amount}} is ready.'


class PureRulesTests(SimpleTestCase):
    def test_placeholders_are_numbered_in_the_order_they_appear(self):
        self.assertEqual(whatsapp_send._shape('Hi {{first_name}},  your  invoice of {{ invoice_amount }}.'), 'Hi {{1}}, your invoice of {{2}}.')

    def test_values_come_back_in_order_and_edited_words_are_caught(self):
        self.assertEqual(whatsapp_send.values_from(OUR_BODY, 'Hi Varun, your invoice of $40.00 is ready.'), ['Varun', '$40.00'])
        self.assertIsNone(whatsapp_send.values_from(OUR_BODY, 'Hey Varun, your invoice of $40.00 is ready.'))
        self.assertIsNone(whatsapp_send.values_from(OUR_BODY, 'Hi Varun, your invoice of $40.00 is ready. Pay fast!'))


class WhatsAppSendingTests(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)
        self.addCleanup(mock.patch.stopall)
        mock.patch('messaging.services.channel_status', return_value=ALL_ON).start()
        self.templates = mock.patch.object(invytra, 'templates', return_value=APPROVED).start()
        self.send_template = mock.patch.object(invytra, 'send_template', return_value={'id': 'cm1', 'wamid': 'wamid.W1'}).start()
        self.send_text = mock.patch.object(invytra, 'send_text', return_value={'id': 'cm2', 'wamid': 'wamid.W2'}).start()
        self.state = mock.patch.object(invytra, 'contact_state', return_value={'optedOut': False, 'windowOpenUntil': self.in_hours(5)}).start()
        Lead.objects.filter(pk=self.lead_a.pk).update(consent_whatsapp=True)
        self.lead_a.refresh_from_db()
        self.tpl = MessageTemplate.objects.create(name='Invoice ready', channel='whatsapp', category='Invoice & payment', teams=['caller', 'support'],
                                                  subject='', body=OUR_BODY, status='active', approval='approved')

    @staticmethod
    def in_hours(h):
        return (timezone.now() + timedelta(hours=h)).isoformat()

    def send(self, body='Hi Varun, your invoice of $40 is ready.', who=None, **over):
        data = {'channel': 'whatsapp', 'subject': '', 'body': body, 'template_id': self.tpl.code, **over}
        return self.as_(who or self.owner).post(f'/api/conversations/{self.lead_a.lead_id}/send', data, format='json')

    # ---- templates ----

    def test_an_approved_template_goes_out_with_its_values(self):
        r = self.send()
        self.assertEqual(r.status_code, 201, r.content)
        args, kwargs = self.send_template.call_args
        self.assertEqual(args[1:4], ('invoice_ready', 'en', {'1': 'Varun', '2': '$40'}))
        self.assertEqual((kwargs['first_name'], kwargs['opt_in']), (self.lead_a.name.split()[0], True))
        self.assertTrue(args[0].startswith('+1'))
        m = ClientMessage.objects.get()
        self.assertEqual((m.channel, m.direction, m.delivery, m.external_id, m.template_name), ('whatsapp', 'out', 'sent', 'wamid.W1', 'Invoice ready'))
        self.assertTrue(AuditEntry.objects.filter(action='message.send').exists())

    def test_edited_template_words_are_refused_and_nothing_is_sent(self):
        r = self.send(body='Hey Varun, your invoice of $40 is ready.')
        self.assertEqual(r.status_code, 400)
        self.assertIn('can’t be edited', str(r.json()))
        self.send_template.assert_not_called()
        self.assertEqual(ClientMessage.objects.get().delivery, 'failed')

    def test_a_template_meta_has_not_approved_is_refused(self):
        self.templates.return_value = []
        r = self.send()
        self.assertEqual(r.status_code, 400)
        self.assertIn('isn’t approved in WhatsApp', str(r.json()))
        self.send_template.assert_not_called()

    def test_the_approved_list_is_asked_for_once_in_a_while_not_every_time(self):
        self.send_template.side_effect = [{'wamid': 'wamid.ONE'}, {'wamid': 'wamid.TWO'}]
        self.send()
        self.send()
        self.assertEqual(self.templates.call_count, 1)

    def test_a_template_with_a_file_in_its_header_is_not_sent_from_here(self):
        self.templates.return_value = [dict(APPROVED[0], headerMedia='document')]
        self.assertEqual(self.send().status_code, 400)
        self.send_template.assert_not_called()

    def test_an_unfilled_value_is_refused(self):
        r = self.send(body='Hi , your invoice of $40 is ready.')
        self.assertEqual(r.status_code, 400)
        self.send_template.assert_not_called()

    # ---- free text and the 24-hour window ----

    def test_free_text_goes_out_inside_the_window(self):
        r = self.send(body='Thanks, we have your documents.', template_id=None)
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self.send_text.call_args[0][1], 'Thanks, we have your documents.')
        self.assertEqual(ClientMessage.objects.get().external_id, 'wamid.W2')
        self.send_template.assert_not_called()

    def test_free_text_outside_the_window_is_refused_with_the_reason(self):
        self.state.return_value = {'optedOut': False, 'windowOpenUntil': None}
        r = self.send(body='Hello again', template_id=None)
        self.assertEqual(r.status_code, 400)
        self.assertIn('24 hours', str(r.json()))
        self.send_text.assert_not_called()
        m = ClientMessage.objects.get()
        self.assertEqual(m.delivery, 'failed')
        self.assertIn('24 hours', m.error)

    def test_a_number_invytra_has_never_heard_from_gets_a_clear_message(self):
        self.state.side_effect = invytra.InvytraError('No contact with that number yet.', 'NOT_FOUND')
        r = self.send(body='Hello', template_id=None)
        self.assertEqual(r.status_code, 400)
        self.assertIn('hasn’t written to our WhatsApp number', str(r.json()))
        self.send_text.assert_not_called()

    def test_an_expired_window_counts_as_closed(self):
        self.state.return_value = {'optedOut': False, 'windowOpenUntil': self.in_hours(-1)}
        self.assertEqual(self.send(body='Hello again', template_id=None).status_code, 400)
        self.send_text.assert_not_called()

    def test_someone_who_opted_out_is_never_messaged(self):
        self.state.return_value = {'optedOut': True, 'windowOpenUntil': self.in_hours(5)}
        r = self.send(body='Hello again', template_id=None)
        self.assertEqual(r.status_code, 400)
        self.assertIn('STOP', str(r.json()))
        self.send_text.assert_not_called()

    # ---- refusals, consent, numbers ----

    def test_invytras_refusal_is_shown_in_plain_words_and_saved_as_not_delivered(self):
        self.send_template.side_effect = invytra.InvytraError(invytra.FRIENDLY['NO_CONSENT'], 'NO_CONSENT')
        r = self.send()
        self.assertEqual(r.status_code, 400)
        self.assertIn('agreed', str(r.json()))
        self.assertEqual(ClientMessage.objects.get().delivery, 'failed')
        self.assertTrue(AuditEntry.objects.filter(action='message.send', result='alert').exists())

    def test_no_whatsapp_consent_means_nothing_is_sent(self):
        Lead.objects.filter(pk=self.lead_a.pk).update(consent_whatsapp=False)
        self.assertEqual(self.send().status_code, 400)
        self.send_template.assert_not_called()
        self.assertFalse(ClientMessage.objects.exists())

    def test_both_numbers_get_the_message_and_the_first_id_is_kept(self):
        Lead.objects.filter(pk=self.lead_a.pk).update(alt_phone='4155550177')
        self.send_template.side_effect = [{'wamid': 'wamid.M'}, {'wamid': 'wamid.ALT'}]
        self.assertEqual(self.send(to='both').status_code, 201)
        self.assertEqual(self.send_template.call_count, 2)
        self.assertEqual(ClientMessage.objects.get().external_id, 'wamid.M')

    def test_a_number_that_cannot_be_a_phone_is_refused(self):
        Lead.objects.filter(pk=self.lead_a.pk).update(phone='12')
        r = self.send()
        self.assertEqual(r.status_code, 400)
        self.assertIn('country code', str(r.json()))
        self.send_template.assert_not_called()


class ChannelStatusTests(SimpleTestCase):
    def test_whatsapp_is_connected_only_when_the_key_is_set(self):
        with override_settings(INVYTRA_API_KEY='', INVYTRA_NUMBER=''):
            self.assertFalse(services.channel_status()['whatsapp']['connected'])
        with override_settings(INVYTRA_API_KEY='inv_x', INVYTRA_NUMBER='918012345678'):
            status = services.channel_status()['whatsapp']
        self.assertEqual((status['connected'], status['name'], status['account']), (True, 'WhatsApp (Invytra)', '+918012345678'))
