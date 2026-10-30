from datetime import timedelta

from django.utils import timezone

from audit.models import AuditEntry
from chat.models import Channel, Member, Message as ChatMessage
from leads.models import LeadEvent
from leads.test_api import LeadApiTestCase
from messaging.models import ClientMessage
from tickets.models import Ticket, TicketMessage

from .models import Review, ScanRule


class CommsMonitorTests(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        self.email = ClientMessage.objects.create(lead=self.lead_a, channel='email', direction='out', subject='Refund', body='We guarantee your refund.', by=self.anita)
        self.wa_ok = ClientMessage.objects.create(lead=self.lead_a, channel='whatsapp', direction='out', body='Please send the W-2.', by=self.anita)
        self.wa_bad = ClientMessage.objects.create(lead=self.lead_a, channel='whatsapp', direction='out', body='you are stupid and useless', by=self.anita)
        self.client_msg = ClientMessage.objects.create(lead=self.lead_a, channel='whatsapp', direction='in', body='Can you guarantee a refund?')
        self.note = LeadEvent.objects.create(lead=self.lead_a, kind='remark', text='Client wants to pay me directly on PayPal', by=self.anita)
        self.ticket = Ticket.objects.create(lead=self.lead_a, subject='Question', channel='Portal', category='Other', source='client', raised_by=None)
        self.reply = TicketMessage.objects.create(ticket=self.ticket, kind='agent', by=self.support, text='Send me your SSN 123-45-6789 here')
        self.asked = TicketMessage.objects.create(ticket=self.ticket, kind='client', text='Hello?')
        self.sys = TicketMessage.objects.create(ticket=self.ticket, kind='sys', text='Ticket created')
        group = Channel.objects.create(kind='group', name='Sales floor', created_by=self.anita)
        Member.objects.create(channel=group, profile=self.anita)
        self.chat = ChatMessage.objects.create(channel=group, by=self.anita, text='last chance, act now, just tell them')

    def get(self, who=None):
        return (who and self.as_(who) or self.as_(self.compliance)).get('/api/compliance/comms')

    def item(self, d, key):
        return next(i for i in d['items'] if i['key'] == key)

    def test_every_channel_is_listed_and_scanned(self):
        d = self.get().json()
        keys = {i['key'] for i in d['items']}
        self.assertEqual(keys, {f'email:{self.email.pk}', f'whatsapp:{self.wa_ok.pk}', f'whatsapp:{self.wa_bad.pk}', f'whatsapp:{self.client_msg.pk}', f'note:{self.note.pk}',
                                f'ticket:{self.reply.pk}', f'ticket:{self.asked.pk}', f'chat:{self.chat.pk}'})  # the system line is left out
        self.assertEqual([h['label'] for h in self.item(d, f'email:{self.email.pk}')['hits']], ['Guaranteed refund promise'])
        self.assertEqual(self.item(d, f'whatsapp:{self.wa_ok.pk}')['hits'], [])
        self.assertEqual([h['label'] for h in self.item(d, f'whatsapp:{self.wa_bad.pk}')['hits']], ['Rude or abusive language'])  # a chat-style rule on WhatsApp
        self.assertEqual([h['label'] for h in self.item(d, f'note:{self.note.pk}')['hits']], ['Off-platform payment'])
        self.assertIn('Sensitive data', [h['label'] for h in self.item(d, f'ticket:{self.reply.pk}')['hits']])
        self.assertIn('High-pressure wording', [h['label'] for h in self.item(d, f'chat:{self.chat.pk}')['hits']])

    def test_direction_people_and_where_to_go(self):
        d = self.get().json()
        out, inbound = self.item(d, f'whatsapp:{self.wa_ok.pk}'), self.item(d, f'whatsapp:{self.client_msg.pk}')
        self.assertEqual((out['dir'], out['by'], out['to']), ('out', 'Anita K.', 'Imran Das'))
        self.assertEqual((inbound['dir'], inbound['from'], inbound['by_id']), ('in', 'Imran Das', None))
        self.assertEqual(self.item(d, f'ticket:{self.asked.pk}')['dir'], 'in')
        self.assertEqual(self.item(d, f'ticket:{self.reply.pk}')['go'], 'ticket/' + self.ticket.ticket_id)
        chat = self.item(d, f'chat:{self.chat.pk}')
        self.assertEqual((chat['to'], chat['internal'], chat['go']), ('Sales floor', True, None))

    def test_opening_it_is_an_audit_alert_because_private_chats_are_read(self):
        self.get()
        self.assertTrue(AuditEntry.objects.filter(action='compliance.archive.chat', result='alert').exists())

    def test_a_verdict_is_shared_with_call_and_email_review(self):
        r = self.as_(self.compliance).post(f'/api/compliance/comms/email/{self.email.pk}', {'status': 'violation', 'note': 'Coached'}, format='json')
        self.assertEqual(r.status_code, 204)
        self.assertEqual(self.item(self.get().json(), f'email:{self.email.pk}')['state'], 'violation')
        review = self.as_(self.compliance).get('/api/compliance/review').json()
        self.assertEqual(next(i for i in review['items'] if i['kind'] == 'email' and i['ref'] == self.email.pk)['state'], 'violation')  # the other screen agrees
        self.as_(self.compliance).post(f'/api/compliance/comms/whatsapp/{self.wa_bad.pk}', {'status': 'clean'}, format='json')
        self.assertEqual(self.item(self.get().json(), f'whatsapp:{self.wa_bad.pk}')['state'], 'clean')
        self.assertEqual(Review.objects.count(), 2)
        self.assertTrue(AuditEntry.objects.filter(action='compliance.review', result='alert').exists())

    def test_verdicts_for_every_kind_and_bad_ones_refused(self):
        for kind, ref in (('sms', self.email.pk), ('whatsapp', self.email.pk), ('nope', 1), ('ticket', self.sys.pk), ('chat', 99999), ('note', 99999)):
            self.assertEqual(self.as_(self.compliance).post(f'/api/compliance/comms/{kind}/{ref}', {'status': 'clean'}, format='json').status_code, 404, (kind, ref))
        self.assertEqual(self.as_(self.compliance).post(f'/api/compliance/comms/chat/{self.chat.pk}', {'status': 'maybe'}, format='json').status_code, 400)
        self.assertEqual(self.as_(self.compliance).post(f'/api/compliance/comms/chat/{self.chat.pk}', {'status': 'violation'}, format='json').status_code, 204)
        self.assertEqual(self.as_(self.compliance).post(f'/api/compliance/comms/ticket/{self.reply.pk}', {'status': 'clean'}, format='json').status_code, 204)

    def test_only_compliance_and_the_owner(self):
        for who in (self.anita, self.support, self.cpa, self.process):
            self.assertEqual(self.get(who).status_code, 403)
            self.assertEqual(self.as_(who).post(f'/api/compliance/comms/email/{self.email.pk}', {'status': 'clean'}, format='json').status_code, 403)
            self.assertEqual(self.as_(who).get('/api/compliance/rules').status_code, 403)
        self.assertEqual(self.get(self.owner).status_code, 200)

    def test_old_messages_drop_out_of_the_window(self):
        ClientMessage.objects.filter(pk=self.email.pk).update(at=timezone.now() - timedelta(days=90))
        self.assertNotIn(f'email:{self.email.pk}', {i['key'] for i in self.get().json()['items']})


class RiskRuleTests(LeadApiTestCase):
    def post(self, **kw):
        return self.as_(self.compliance).post('/api/compliance/rules', {'label': 'Fee promise', 'pattern': 'no fee|free filing', 'severity': 'Medium', **kw}, format='json')

    def test_rules_start_with_the_standard_phrases_and_can_be_added_changed_switched_off_and_deleted(self):
        d = self.as_(self.compliance).get('/api/compliance/rules').json()
        self.assertGreaterEqual(len(d['rules']), 6)
        r = self.post(label='Discount promise', pattern='half price')
        self.assertEqual(r.status_code, 201, r.content)
        rule = next(x for x in r.json()['rules'] if x['label'] == 'Discount promise')
        put = lambda body: self.as_(self.compliance).put(f'/api/compliance/rules/{rule["id"]}', body, format='json')
        self.assertEqual(put({'label': 'Discount promise', 'pattern': 'half price|50% off', 'severity': 'High', 'text_only': True}).status_code, 200)
        self.assertEqual(ScanRule.objects.get(pk=rule['id']).pattern, 'half price|50% off')
        self.assertTrue(put({'off': True}).json()['rules'][-1]['off'])
        self.assertEqual(self.as_(self.compliance).delete(f'/api/compliance/rules/{rule["id"]}').status_code, 200)
        self.assertEqual(self.as_(self.compliance).delete(f'/api/compliance/rules/{rule["id"]}').status_code, 404)
        self.assertEqual(AuditEntry.objects.filter(action='compliance.rule').count(), 4)

    def test_a_switched_off_rule_stops_flagging_and_a_new_rule_starts(self):
        ClientMessage.objects.create(lead=self.lead_a, channel='email', direction='out', body='This is free filing for you.', by=self.anita)
        self.post()
        hits = lambda: [h['label'] for i in self.as_(self.compliance).get('/api/compliance/comms').json()['items'] for h in i['hits']]
        self.assertIn('Fee promise', hits())
        rid = ScanRule.objects.get(label='Fee promise').pk
        self.as_(self.compliance).put(f'/api/compliance/rules/{rid}', {'off': True}, format='json')
        self.assertNotIn('Fee promise', hits())

    def test_bad_rules_are_refused(self):
        for bad in ({'label': ''}, {'label': 'x' * 81}, {'pattern': ''}, {'pattern': 'x' * 201}, {'pattern': '(unclosed'}, {'pattern': '(a+)+$'}, {'pattern': '(.*)*x'}, {'severity': 'Low'}):
            self.assertEqual(self.post(**bad).status_code, 400, bad)
        self.assertEqual(ScanRule.objects.filter(label='Fee promise').count(), 0)
