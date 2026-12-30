from unittest import mock

from accounts.models import RolePermissions
from audit.models import AuditEntry
from leads.models import Lead
from leads.test_api import LeadApiTestCase

from . import conversations
from .models import ClientMessage, MessageTemplate

ALL_ON = {c: {'connected': True, 'name': c, 'account': ''} for c in ('email', 'whatsapp', 'sms')}
EMAIL_ONLY = {**ALL_ON, 'whatsapp': {**ALL_ON['whatsapp'], 'connected': False}, 'sms': {**ALL_ON['sms'], 'connected': False}}


class ConversationTestCase(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        self.status = mock.patch('messaging.services.channel_status', return_value=EMAIL_ONLY).start()
        self.deliver = mock.patch('messaging.conversations.deliver_email').start()
        mock.patch('messaging.conversations.deliver_sms', return_value='SMtest').start()  # no phone provider in these tests
        ids = iter(range(1, 1000))
        mock.patch('messaging.conversations.deliver_whatsapp', side_effect=lambda *a, **k: f'wamid.TEST{next(ids)}').start()  # nothing real goes to WhatsApp
        self.addCleanup(mock.patch.stopall)

    def send(self, who, lead=None, **over):
        data = {'channel': 'email', 'subject': 'Your return', 'body': 'Hello, an update on your return.', **over}
        return self.as_(who).post(f'/api/conversations/{(lead or self.lead_a).lead_id}/send', data, format='json')

    def template(self, **over):
        fields = dict(name='Update', channel='email', category='Follow-up', teams=['caller', 'support'], subject='Hello {{first_name}}',
                      body='Hi {{first_name}}, from {{sender_name}}.', status='active')
        return MessageTemplate.objects.create(**{**fields, **over})


class SendingTests(ConversationTestCase):
    def test_owner_sends_an_email_and_it_is_saved(self):
        r = self.send(self.owner)
        self.assertEqual(r.status_code, 201, r.content)
        m = ClientMessage.objects.get()
        self.assertEqual((m.channel, m.direction, m.delivery, m.by_id), ('email', 'out', 'sent', self.owner.pk))
        self.deliver.assert_called_once_with(self.lead_a, 'Your return', 'Hello, an update on your return.', 'main', html=None, sender=self.owner, attachments=None)

    def test_agent_messages_their_own_lead_but_cannot_see_anothers(self):
        self.assertEqual(self.send(self.anita).status_code, 201)
        self.assertEqual(self.send(self.anita, lead=self.lead_d).status_code, 404)
        self.assertEqual(ClientMessage.objects.count(), 1)

    def test_channels_not_connected_are_refused_and_nothing_is_saved(self):
        for channel in ('whatsapp', 'sms'):
            r = self.send(self.owner, channel=channel, subject='')
            self.assertEqual(r.status_code, 400, channel)
            self.assertIn('not connected', str(r.json()).lower())
        self.assertFalse(ClientMessage.objects.exists())

    def test_role_channel_rules_follow_the_roles_screen(self):
        self.status.return_value = ALL_ON
        self.assertEqual(self.send(self.process, channel='sms', subject='').status_code, 400)  # Process: email only
        RolePermissions.objects.create(role='process', changes={'comm.sms': True})
        self.assertEqual(self.send(self.process, channel='sms', subject='').status_code, 201)
        self.assertEqual(self.send(self.support, channel='whatsapp', subject='').status_code, 201)

    def test_consent_and_missing_address(self):
        self.status.return_value = ALL_ON
        Lead.objects.filter(pk=self.lead_a.pk).update(consent_sms=False, consent_whatsapp=False)
        for channel in ('sms', 'whatsapp'):
            r = self.send(self.owner, channel=channel, subject='')
            self.assertEqual(r.status_code, 400, channel)
            self.assertIn('consent', str(r.json()))
        self.assertEqual(self.send(self.owner, lead=self.lead_d).status_code, 400)  # no email address on file

    def test_do_not_contact_leads_cannot_be_messaged(self):
        Lead.objects.filter(pk=self.lead_a.pk).update(status='dnc')
        self.assertEqual(self.send(self.owner).status_code, 403)
        self.assertFalse(ClientMessage.objects.exists())

    def test_bad_messages_are_refused(self):
        for over in (dict(body=' '), dict(subject=' '), dict(channel='fax'), dict(body='My SSN is 123-45-6789'),
                     dict(body='Pay into 0012345678901234'), dict(body='Hi {{first_name}}'), dict(subject='Re {{doc_link}}')):
            self.assertEqual(self.send(self.owner, **over).status_code, 400, over)
        self.assertFalse(ClientMessage.objects.exists())
        self.deliver.assert_not_called()

    def test_who_cannot_send(self):
        for who in (self.compliance, self.cpa):
            self.assertIn(self.send(who).status_code, (403, 404), who.role)
        self.assertFalse(ClientMessage.objects.exists())

    def test_needs_sign_in_and_two_factor(self):
        self.client.credentials()
        self.assertEqual(self.client.post(f'/api/conversations/{self.lead_a.lead_id}/send', {}, format='json').status_code, 401)
        self.assertEqual(self.as_(self.owner, aal='aal1').get('/api/conversations').status_code, 403)


class TemplateUseTests(ConversationTestCase):
    def test_using_a_template_counts_and_is_named(self):
        t = self.template()
        r = self.send(self.anita, template_id=t.code)
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(ClientMessage.objects.get().template_name, 'Update')
        t.refresh_from_db()
        self.assertEqual(t.uses, 1)

    def test_templates_that_cannot_be_used(self):
        self.status.return_value = ALL_ON
        cases = [self.template(teams=['support']),                      # not for this team
                 self.template(status='draft'),                         # draft
                 self.template(channel='sms', subject=''),              # wrong channel
                 self.template(channel='whatsapp', subject='', approval='pending')]
        for t in cases:
            r = self.send(self.anita, template_id=t.code)
            self.assertEqual(r.status_code, 400, t.name + t.channel)
        self.assertEqual(self.send(self.anita, template_id='TPL-9999').status_code, 400)
        self.assertFalse(ClientMessage.objects.exists())

    def test_approved_whatsapp_template_works(self):
        self.status.return_value = ALL_ON
        t = self.template(channel='whatsapp', subject='', approval='approved')
        self.assertEqual(self.send(self.anita, channel='whatsapp', subject='', template_id=t.code).status_code, 201)


class DeliveryFailureTests(ConversationTestCase):
    def test_failed_email_is_kept_as_not_delivered_and_logged(self):
        t = self.template()
        self.deliver.side_effect = OSError('mail server down')
        r = self.send(self.owner, template_id=t.code)
        self.assertEqual(r.status_code, 400)
        m = ClientMessage.objects.get()
        self.assertEqual((m.delivery, m.error), ('failed', 'mail server down'))
        t.refresh_from_db()
        self.assertEqual(t.uses, 0)
        self.assertTrue(AuditEntry.objects.filter(action='message.send', result='alert').exists())


class ReadingTests(ConversationTestCase):
    def setUp(self):
        super().setUp()
        self.send(self.owner)
        ClientMessage.objects.create(lead=self.lead_d, channel='email', direction='out', subject='S', body='Other agent lead', by=self.owner)
        conversations.record_inbound(self.lead_a, 'whatsapp', 'Thanks, will upload tonight')

    def listed(self, who, **params):
        return self.as_(who).get('/api/conversations', params).json()

    def test_agent_lists_only_their_leads_and_owner_lists_all(self):
        self.assertEqual([c['lead_id'] for c in self.listed(self.anita)['conversations']], [self.lead_a.lead_id])
        self.assertEqual({c['lead_id'] for c in self.listed(self.owner)['conversations']}, {self.lead_a.lead_id, self.lead_d.lead_id})
        self.assertEqual({c['lead_id'] for c in self.listed(self.compliance)['conversations']}, {self.lead_a.lead_id, self.lead_d.lead_id})

    def test_last_message_unseen_search_and_channel_filter(self):
        row = self.listed(self.owner)['conversations'][0]
        self.assertEqual((row['lead_id'], row['unseen'], row['last']['channel'], row['last']['direction']), (self.lead_a.lead_id, 1, 'whatsapp', 'in'))
        self.assertEqual([c['name'] for c in self.listed(self.owner, q='varun')['conversations']], ['Varun S.'])
        self.assertEqual([c['lead_id'] for c in self.listed(self.owner, channel='whatsapp')['conversations']], [self.lead_a.lead_id])

    def test_roles_without_communication_cannot_open(self):
        for who in (self.cpa,):
            self.assertEqual(self.as_(who).get('/api/conversations').status_code, 403, who.role)
            self.assertEqual(self.as_(who).get(f'/api/conversations/{self.lead_a.lead_id}').status_code, 403, who.role)

    def test_agent_cannot_open_another_agents_conversation(self):
        self.assertEqual(self.as_(self.anita).get(f'/api/conversations/{self.lead_d.lead_id}').status_code, 404)
        self.assertEqual(self.as_(self.anita).get('/api/conversations/L-NOPE').status_code, 404)

    def test_detail_for_a_sender(self):
        self.template(name='Visible'); self.template(name='Other team', teams=['support']); self.template(name='A draft', status='draft')
        d = self.as_(self.anita).get(f'/api/conversations/{self.lead_a.lead_id}').json()
        self.assertEqual([m['direction'] for m in d['messages']], ['out', 'in'])
        self.assertEqual(d['lead']['name'], 'Imran Das')
        self.assertEqual({t['name'] for t in d['templates']}, {'Visible'})
        self.assertEqual(d['variables']['first_name'], 'Imran')
        self.assertEqual(d['variables']['sender_name'], 'Anita K.')
        self.assertEqual(d['channels']['email']['reason'], '')
        self.assertIn('Not connected', d['channels']['sms']['reason'])
        self.assertTrue(d['can_send'])

    def test_detail_is_read_only_for_compliance(self):
        d = self.as_(self.compliance).get(f'/api/conversations/{self.lead_a.lead_id}').json()
        self.assertEqual((d['can_send'], d['templates'], d['read_only_reason']), (False, [], 'Read-only view.'))
        self.assertEqual(len(d['messages']), 2)

    def test_dnc_lead_explains_why(self):
        Lead.objects.filter(pk=self.lead_a.pk).update(status='dnc')
        d = self.as_(self.owner).get(f'/api/conversations/{self.lead_a.lead_id}').json()
        self.assertEqual((d['can_send'], d['read_only_reason']), (False, 'This client asked not to be contacted.'))

    def test_marking_read(self):
        self.as_(self.compliance).post(f'/api/conversations/{self.lead_a.lead_id}/read')
        self.assertEqual(self.listed(self.owner)['conversations'][0]['unseen'], 1)  # Compliance reading doesn't clear it
        self.assertEqual(self.as_(self.anita).post(f'/api/conversations/{self.lead_a.lead_id}/read').status_code, 204)
        self.assertEqual(self.listed(self.owner)['conversations'][0]['unseen'], 0)

    def test_viewing_is_audit_logged_and_sending_never_logs_the_text(self):
        self.as_(self.compliance).get(f'/api/conversations/{self.lead_a.lead_id}')
        self.assertTrue(AuditEntry.objects.filter(action='conversation.view', user_label=self.compliance.full_name).exists())
        self.send(self.owner, body='A very private sentence here')
        self.assertTrue(AuditEntry.objects.filter(action='message.send', record__contains='Email').exists())
        self.assertFalse(AuditEntry.objects.filter(record__contains='private').exists())
