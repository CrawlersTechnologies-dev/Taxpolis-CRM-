from unittest import mock

from django.core.cache import cache
from django.test import override_settings

from accounts.models import Role
from audit.models import AuditEntry
from leads.models import Lead
from leads.test_api import LeadApiTestCase

from . import invytra, numbers
from .models import ClientMessage, StrayMessage, WhatsAppNumber

ALL_ON = {c: {'connected': True, 'name': c, 'account': ''} for c in ('email', 'whatsapp', 'sms')}
BILLING_NO, SUPPORT_NO = '15558420008', '15558771128'
LIVE = [{'id': 'n1', 'phone': BILLING_NO, 'displayPhone': '+1 555-842-0008', 'name': 'Taxpolis', 'status': 'connected'},
        {'id': 'n2', 'phone': SUPPORT_NO, 'displayPhone': '+1 555-877-1128', 'name': 'Taxopolis', 'status': 'connected'}]


@override_settings(INVYTRA_API_KEY="inv_test")
class WhatsAppNumbersTests(LeadApiTestCase):
    """Billing sends from one business number and everyone else from the other; replies go to the team that owns the number."""

    def setUp(self):
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)
        self.addCleanup(mock.patch.stopall)
        mock.patch('messaging.services.channel_status', return_value=ALL_ON).start()
        mock.patch.object(invytra, 'numbers', return_value=LIVE).start()
        self.billing = self.person(Role.BILLING, 'Kiran B.')
        Lead.objects.filter(pk=self.lead_a.pk).update(consent_whatsapp=True)
        self.url = '/api/admin/whatsapp-numbers'

    def configure(self):
        body = {'numbers': [{'phone': BILLING_NO, 'label': 'Billing', 'teams': ['billing'], 'is_default': False},
                            {'phone': SUPPORT_NO, 'label': 'Support', 'teams': [], 'is_default': True}]}
        r = self.as_(self.owner).put(self.url, body, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        return r

    # ---- the Owner's setting ----

    def test_the_screen_lists_both_numbers_from_invytra(self):
        d = self.as_(self.owner).get(self.url).json()
        self.assertEqual([(n['phone'], n['name']) for n in d['numbers']], [(BILLING_NO, 'Taxpolis'), (SUPPORT_NO, 'Taxopolis')])
        self.assertFalse(d['set_up'])
        self.assertIn('billing', [t['key'] for t in d['teams']])
        self.assertNotIn('owner', [t['key'] for t in d['teams']])

    def test_saving_is_audited_and_read_back(self):
        d = self.configure().json()
        self.assertTrue(d['set_up'])
        by = {n['phone']: n for n in d['numbers']}
        self.assertEqual((by[BILLING_NO]['teams'], by[BILLING_NO]['label'], by[SUPPORT_NO]['is_default']), (['billing'], 'Billing', True))
        self.assertTrue(AuditEntry.objects.filter(action='admin.whatsapp_numbers').exists())

    def test_bad_settings_are_refused(self):
        def put(numbers_):
            return self.as_(self.owner).put(self.url, {'numbers': numbers_}, format='json')
        self.assertEqual(put([{'phone': BILLING_NO, 'teams': ['billing']}, {'phone': SUPPORT_NO, 'teams': ['billing'], 'is_default': True}]).status_code, 400)  # one team, two numbers
        self.assertEqual(put([{'phone': BILLING_NO, 'teams': ['billing']}, {'phone': SUPPORT_NO, 'teams': []}]).status_code, 400)  # no default
        self.assertEqual(put([{'phone': BILLING_NO, 'teams': [], 'is_default': True}, {'phone': SUPPORT_NO, 'teams': [], 'is_default': True}]).status_code, 400)  # two defaults
        self.assertEqual(put([{'phone': BILLING_NO, 'teams': ['owner'], 'is_default': True}]).status_code, 400)  # not a team
        self.assertEqual(self.as_(self.owner).put(self.url, {}, format='json').status_code, 400)
        self.assertFalse(WhatsAppNumber.objects.exists())

    def test_only_the_owner_and_an_empty_list_switches_it_off(self):
        for who in (self.billing, self.support, self.anita):
            self.assertEqual(self.as_(who).get(self.url).status_code, 403)
            self.assertEqual(self.as_(who).put(self.url, {'numbers': []}, format='json').status_code, 403)
        self.configure()
        self.assertEqual(self.as_(self.owner).put(self.url, {'numbers': []}, format='json').status_code, 200)
        self.assertFalse(WhatsAppNumber.objects.exists())

    # ---- which number sends ----

    def test_billing_uses_its_number_and_everyone_else_the_default(self):
        self.assertEqual(numbers.sending_for(self.billing), '')  # nothing set up: Invytra's own choice, as before
        self.configure()
        self.assertEqual(numbers.sending_for(self.billing), BILLING_NO)
        for who in (self.anita, self.support, self.process, self.cpa):
            self.assertEqual(numbers.sending_for(who), SUPPORT_NO, who.role)

    def test_a_later_number_can_be_given_to_another_team(self):
        self.as_(self.owner).put(self.url, {'numbers': [
            {'phone': BILLING_NO, 'teams': ['billing'], 'is_default': False},
            {'phone': SUPPORT_NO, 'teams': ['support'], 'is_default': True}]}, format='json')
        self.assertEqual(numbers.sending_for(self.support), SUPPORT_NO)
        self.assertEqual(numbers.sending_for(self.anita), SUPPORT_NO)  # not named anywhere: the default

    def test_a_template_goes_from_the_senders_team_number(self):
        from .models import MessageTemplate
        self.configure()
        tpl = MessageTemplate.objects.create(name='Hello', channel='whatsapp', category='Introduction', teams=['caller', 'support', 'billing'], subject='',
                                             body='Hi {{first_name}}', status='active', approval='approved')
        mock.patch.object(invytra, 'templates', return_value=[{'name': 'hello', 'language': 'en', 'status': 'approved', 'headerMedia': None, 'body': 'Hi {{1}}'}]).start()
        send = mock.patch.object(invytra, 'send_template', return_value={'wamid': 'w1'}).start()
        r = self.as_(self.anita).post(f'/api/conversations/{self.lead_a.lead_id}/send',
                                      {'channel': 'whatsapp', 'subject': '', 'body': 'Hi Imran', 'template_id': tpl.code}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(send.call_args.kwargs['from_number'], SUPPORT_NO)
        self.assertEqual(ClientMessage.objects.get().number, SUPPORT_NO)

    def test_a_free_text_reply_goes_from_the_number_the_client_wrote_to(self):
        self.configure()
        ClientMessage.objects.create(lead=self.lead_a, channel='whatsapp', direction='in', body='Hello', delivery='received', seen=False, number=SUPPORT_NO)
        mock.patch.object(invytra, 'contact_state', return_value={'optedOut': False, 'windowOpenUntil': '2999-01-01T00:00:00+00:00'}).start()
        send = mock.patch.object(invytra, 'send_text', return_value={'wamid': 'w2'}).start()
        r = self.as_(self.owner).post(f'/api/conversations/{self.lead_a.lead_id}/send', {'channel': 'whatsapp', 'subject': '', 'body': 'Thanks!'}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(send.call_args.kwargs['from_number'], SUPPORT_NO)

    # ---- which number a reply arrived on, and who sees it ----

    def test_the_number_a_message_arrived_on_is_saved(self):
        from . import invytra_events
        data = {'id': 'wamid.IN1', 'from': '17035550101', 'to': BILLING_NO, 'number': {'id': 'n1', 'phone': BILLING_NO}, 'direction': 'in', 'type': 'text', 'text': 'Hi', 'body': 'Hi'}
        invytra_events.handle(None, {'event': 'whatsapp.message.received', 'data': data})
        self.assertEqual(ClientMessage.objects.get().number, BILLING_NO)
        stray = dict(data, id='wamid.IN2', **{'from': '14155550000'}, number={'id': 'n2', 'phone': SUPPORT_NO})
        invytra_events.handle(None, {'event': 'whatsapp.message.received', 'data': stray})
        self.assertEqual(StrayMessage.objects.get().number, SUPPORT_NO)

    def chat(self, who):
        return [m['body'] for m in self.as_(who).get(f'/api/conversations/{self.lead_a.lead_id}').json()['messages']]

    def test_replies_are_seen_only_by_the_team_that_owns_the_number(self):
        ClientMessage.objects.create(lead=self.lead_a, channel='whatsapp', direction='in', body='to billing', delivery='received', number=BILLING_NO)
        ClientMessage.objects.create(lead=self.lead_a, channel='whatsapp', direction='in', body='to support', delivery='received', number=SUPPORT_NO)
        ClientMessage.objects.create(lead=self.lead_a, channel='whatsapp', direction='in', body='older, no number', delivery='received')
        self.assertEqual(len(self.chat(self.anita)), 3)  # nothing set up yet: everyone sees everything, as before
        self.configure()
        self.assertEqual(sorted(self.chat(self.anita)), ['older, no number', 'to support'])
        self.assertEqual(sorted(self.chat(self.owner)), ['older, no number', 'to billing', 'to support'])
        self.assertEqual(len(self.chat(self.compliance)), 3)  # Compliance sees every number
        self.assertTrue(numbers.may_see(self.billing, BILLING_NO))
        self.assertFalse(numbers.may_see(self.billing, SUPPORT_NO))

    def test_the_conversation_list_and_the_whatsapp_inbox_follow_the_same_rule(self):
        self.configure()
        ClientMessage.objects.create(lead=self.lead_a, channel='whatsapp', direction='in', body='to billing only', delivery='received', number=BILLING_NO)
        ClientMessage.objects.create(lead=self.lead_d, channel='whatsapp', direction='in', body='to support', delivery='received', number=SUPPORT_NO)
        StrayMessage.objects.create(phone='14155550000', phone_key='4155550000', body='unknown on billing', number=BILLING_NO)
        # the Support person sees the support chat; Anita's own lead_a chat (on the Billing number) is hidden from her
        listed = {c['lead_id'] for c in self.as_(self.support).get('/api/conversations').json()['conversations']}
        self.assertNotIn(self.lead_a.lead_id, listed)
        listed_owner = {c['lead_id'] for c in self.as_(self.owner).get('/api/conversations').json()['conversations']}
        self.assertIn(self.lead_a.lead_id, listed_owner)
        inbox = self.as_(self.support).get('/api/whatsapp/inbox').json()
        self.assertFalse(any(t['key'].startswith('U:') for t in inbox['threads']))  # the stray on the Billing number is not theirs
        self.assertTrue(any(t['key'].startswith('U:') for t in self.as_(self.owner).get('/api/whatsapp/inbox').json()['threads']))
