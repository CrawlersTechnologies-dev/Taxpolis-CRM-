from datetime import timedelta

from django.utils import timezone

from accounts.models import Role, RolePermissions
from audit.models import AuditEntry
from leads.test_api import LeadApiTestCase
from securedata.scan import sensitive_kind
from work.models import Notification, Task

from .models import Ticket, TicketMessage


class SensitiveScanTests(LeadApiTestCase):
    def test_finds_ssn_and_long_numbers(self):
        self.assertEqual(sensitive_kind('my ssn is 123-45-6789 ok'), 'SSN')
        self.assertEqual(sensitive_kind('123 45 6789'), 'SSN')
        self.assertEqual(sensitive_kind('use 123456789'), 'SSN')
        self.assertEqual(sensitive_kind('account 0012345678901234'), 'account number')
        self.assertEqual(sensitive_kind('acct 1234 5678 9012'), 'account number')

    def test_ignores_ordinary_text(self):
        for text in ('Where is my refund?', 'Call me on 703 555 0101', 'Invoice TX-4101 for $450', 'Zip 75001', 'Phone +91 98765 43210', 'Call 1 703 555 0101', ''):
            self.assertIsNone(sensitive_kind(text), text)


class TicketTestCase(LeadApiTestCase):
    def make(self, subject='Where is my refund?', lead=None, **extra):
        data = {'lead_id': (lead or self.lead_a).lead_id, 'subject': subject, 'body': 'Any update?', 'channel': 'WhatsApp', **extra}
        r = self.as_(self.support).post('/api/tickets', data, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        return r.json()


class RaisingTests(TicketTestCase):
    def test_support_raises_a_ticket_and_owns_it(self):
        t = self.make()
        self.assertEqual(t['id'], f'TK-{1000 + Ticket.objects.get().pk}')
        self.assertEqual((t['status'], t['priority'], t['source']), ('open', 'Normal', 'team'))
        self.assertEqual(t['owner']['name'], 'Meera J.')
        self.assertEqual([m['kind'] for m in t['messages']], ['client'])
        self.assertEqual(t['messages'][0]['text'], 'Any update?')

    def test_irs_notice_defaults_to_urgent(self):
        self.assertEqual(self.make(category='IRS notice')['priority'], 'Urgent')

    def test_agent_raises_for_their_lead_unowned_and_sees_only_theirs(self):
        r = self.as_(self.anita).post('/api/tickets', {'lead_id': self.lead_a.lead_id, 'subject': 'Change bank', 'channel': 'Portal'}, format='json')
        self.assertEqual(r.status_code, 201)
        t = r.json()
        self.assertEqual((t['source'], t['owner']), ('agent', None))
        self.make('Another one', lead=self.lead_d)
        listed = self.as_(self.anita).get('/api/tickets').json()['tickets']
        self.assertEqual([x['id'] for x in listed], [t['id']])

    def test_agent_cannot_raise_for_a_lead_they_cannot_see(self):
        r = self.as_(self.anita).post('/api/tickets', {'lead_id': self.lead_d.lead_id, 'subject': 'Nope', 'channel': 'Email'}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertFalse(Ticket.objects.exists())

    def test_compliance_cannot_raise(self):
        r = self.as_(self.compliance).post('/api/tickets', {'lead_id': self.lead_a.lead_id, 'subject': 'Hello', 'channel': 'Email'}, format='json')
        self.assertEqual(r.status_code, 403)

    def test_bad_input_is_refused(self):
        post = lambda **d: self.as_(self.support).post('/api/tickets', {'lead_id': self.lead_a.lead_id, 'subject': 'Subject', 'channel': 'Email', **d}, format='json').status_code
        self.assertEqual(post(channel='Pigeon'), 400)
        self.assertEqual(post(category='Nope'), 400)
        self.assertEqual(post(priority='Whenever'), 400)
        self.assertEqual(post(subject='  '), 400)
        self.assertEqual(post(lead_id='L-NOPE'), 400)
        self.assertFalse(Ticket.objects.exists())

    def test_ssn_in_a_ticket_is_blocked(self):
        r = self.as_(self.support).post('/api/tickets', {'lead_id': self.lead_a.lead_id, 'subject': 'SSN 123-45-6789', 'channel': 'Email'}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertIn('SSN', r.json()['detail'] if 'detail' in r.json() else str(r.json()))
        self.assertFalse(Ticket.objects.exists())


class WhoSeesTicketsTests(TicketTestCase):
    def test_support_owner_and_compliance_see_all(self):
        self.make()
        for who in (self.support, self.owner, self.compliance):
            self.assertEqual(len(self.as_(who).get('/api/tickets').json()['tickets']), 1, who.role)

    def test_others_see_none_and_cannot_open(self):
        t = self.make()
        for who in (self.process, self.cpa, self.anita):
            self.assertEqual(self.as_(who).get('/api/tickets').json()['tickets'], [], who.role)
            self.assertEqual(self.as_(who).get(f"/api/tickets/{t['id']}").status_code, 404, who.role)

    def test_unknown_ticket_is_not_found(self):
        self.assertEqual(self.as_(self.support).get('/api/tickets/TK-9999').status_code, 404)

    def test_needs_sign_in_and_two_factor(self):
        self.assertEqual(self.client.get('/api/tickets').status_code, 401)
        self.assertEqual(self.as_(self.support, aal='aal1').get('/api/tickets').status_code, 403)

    def test_roles_screen_switch_decides_who_can_work_tickets(self):
        t = self.make()
        body = {'text': 'We are checking.'}
        self.assertEqual(self.as_(self.process).post(f"/api/tickets/{t['id']}/reply", body, format='json').status_code, 404)
        RolePermissions.objects.create(role='process', changes={'mod.support': True})
        self.assertEqual(self.as_(self.process).post(f"/api/tickets/{t['id']}/reply", body, format='json').status_code, 200)
        RolePermissions.objects.create(role='support', changes={'mod.support': False})
        # Switched off, Support still sees the tickets they raised themselves, but can no longer work them.
        self.assertEqual(self.as_(self.support).post(f"/api/tickets/{t['id']}/reply", body, format='json').status_code, 403)
        self.assertEqual(self.as_(self.support).get('/api/tickets').json()['can_work'], False)


class WorkingATicketTests(TicketTestCase):
    def test_reply_records_first_response_once(self):
        t = self.make()
        r = self.as_(self.support).post(f"/api/tickets/{t['id']}/reply", {'text': 'Checking now.'}, format='json')
        self.assertEqual(r.status_code, 200)
        first = Ticket.objects.get().first_response_at
        self.assertIsNotNone(first)
        self.as_(self.support).post(f"/api/tickets/{t['id']}/reply", {'text': 'More news.'}, format='json')
        self.assertEqual(Ticket.objects.get().first_response_at, first)
        self.assertEqual([m['kind'] for m in r.json()['messages']], ['client', 'agent'])

    def test_empty_ssn_and_closed_replies_are_refused(self):
        t = self.make()
        reply = lambda text: self.as_(self.support).post(f"/api/tickets/{t['id']}/reply", {'text': text}, format='json').status_code
        self.assertEqual(reply('  '), 400)
        self.assertEqual(reply('Your SSN 123-45-6789 is on file'), 400)
        self.assertEqual(TicketMessage.objects.count(), 1)
        self.as_(self.support).post(f"/api/tickets/{t['id']}/close")
        self.assertEqual(reply('Too late'), 400)

    def test_close_and_reopen(self):
        t = self.make()
        r = self.as_(self.support).post(f"/api/tickets/{t['id']}/close")
        self.assertEqual((r.json()['status'], r.json()['csat_sent']), ('closed', True))
        self.assertIsNotNone(Ticket.objects.get().closed_at)
        r = self.as_(self.support).post(f"/api/tickets/{t['id']}/reopen")
        self.assertEqual(r.json()['status'], 'open')
        self.assertIsNone(Ticket.objects.get().closed_at)
        self.assertEqual([m['kind'] for m in r.json()['messages']], ['client', 'sys', 'sys'])

    def test_update_category_priority_and_owner(self):
        t = self.make()
        patch = lambda **d: self.as_(self.support).patch(f"/api/tickets/{t['id']}", d, format='json')
        r = patch(category='Billing', priority='High', owner_id=self.owner.id)
        self.assertEqual((r.status_code, r.json()['category'], r.json()['priority'], r.json()['owner']['name']), (200, 'Billing', 'High', 'Upaad'))
        self.assertEqual(patch(owner_id=self.anita.id).status_code, 400)  # an agent can't own tickets
        self.assertEqual(patch(priority='Whenever').status_code, 400)
        self.assertEqual(patch(owner_id=None).json()['owner'], None)

    def test_only_the_support_team_can_change_a_ticket(self):
        t = self.make()
        for who in (self.compliance,):
            c = self.as_(who)
            self.assertEqual(c.patch(f"/api/tickets/{t['id']}", {'priority': 'High'}, format='json').status_code, 403)
            self.assertEqual(c.post(f"/api/tickets/{t['id']}/close").status_code, 403)
            self.assertEqual(c.post(f"/api/tickets/{t['id']}/reply", {'text': 'hi'}, format='json').status_code, 403)
        self.assertEqual(Ticket.objects.get().status, 'open')

    def test_convert_to_task(self):
        t = self.make()
        r = self.as_(self.support).post(f"/api/tickets/{t['id']}/convert", {'team': 'CPA'}, format='json')
        self.assertEqual(r.status_code, 200)
        task = Task.objects.get()
        self.assertEqual((task.role, task.lead_id), (Role.CPA, self.lead_a.pk))
        self.assertIn(t['id'], task.title)
        self.assertEqual(r.json()['messages'][-1]['kind'], 'sys')
        self.assertEqual(self.as_(self.support).post(f"/api/tickets/{t['id']}/convert", {'team': 'HR'}, format='json').status_code, 400)

    def test_converting_to_a_task_tells_the_team_and_the_task_shows_on_their_my_work(self):
        self.billing = self.person(Role.BILLING, 'Bill B.')
        t = self.make()
        self.as_(self.support).post(f"/api/tickets/{t['id']}/convert", {'team': 'Billing'}, format='json')
        mine = Notification.objects.filter(recipient=self.billing)
        self.assertEqual(mine.count(), 1)
        self.assertIn(t['id'], mine.get().text)
        home = self.as_(self.billing).get('/api/work/home').json()
        self.assertIn(t['id'], ' '.join(x['title'] for x in home['tasks']))
        self.assertEqual(self.as_(self.billing).get('/api/work/badges').json()['home'][0], 1)
        self.assertFalse(Notification.objects.filter(recipient=self.support).exists())  # not the person who converted it

    def test_a_ticket_can_become_a_task_for_support_or_for_the_clients_own_agent(self):
        t = self.make()
        other_agent = self.person(Role.CALLER, 'Other Agent')
        self.assertIn(self.as_(self.process).post(f"/api/tickets/{t['id']}/convert", {'team': 'Agent'}, format='json').status_code, (403, 404))  # only people who work tickets
        r = self.as_(self.support).post(f"/api/tickets/{t['id']}/convert", {'team': 'Agent'}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        task = Task.objects.get(title__startswith=t['id'])
        self.assertEqual(task.assignee_id, self.lead_a.owner_id)  # the client's own agent, not every agent
        self.assertFalse(Notification.objects.filter(recipient=other_agent).exists())
        self.assertEqual(Notification.objects.filter(recipient_id=self.lead_a.owner_id).count(), 1)
        self.assertEqual(self.as_(self.support).post(f"/api/tickets/{t['id']}/convert", {'team': 'Support'}, format='json').status_code, 200)
        self.assertTrue(Task.objects.filter(role=Role.SUPPORT, assignee__isnull=True).exists())
        self.assertIn('Support', self.as_(self.support).get('/api/tickets/meta').json()['teams'])

    def test_detail_shows_case_and_repeat_issues(self):
        for n in range(3):
            t = self.make(f'Question {n}')
        d = self.as_(self.support).get(f"/api/tickets/{t['id']}").json()
        self.assertEqual(d['repeats'], 3)
        self.assertIsNone(d['case'])
        self.assertTrue(d['can_work'])


class ListingTests(TicketTestCase):
    def setUp(self):
        super().setUp()
        self.a = self.make('Normal one')
        self.b = self.make('Urgent one', category='IRS notice')
        self.c = self.make('Closed one')
        self.as_(self.support).post(f"/api/tickets/{self.c['id']}/close")

    def get(self, who=None, **params):
        return self.as_(who or self.support).get('/api/tickets', params).json()

    def test_filters_and_counts(self):
        data = self.get()
        self.assertEqual(data['counts'], {'open': 2, 'risk': 0, 'mine': 2, 'closed': 1})
        self.assertEqual({t['id'] for t in data['tickets']}, {self.a['id'], self.b['id']})
        self.assertEqual([t['id'] for t in self.get(filter='closed')['tickets']], [self.c['id']])
        self.assertEqual(self.get(filter='bad', who=self.support) if False else self.as_(self.support).get('/api/tickets', {'filter': 'bad'}).status_code, 400)

    def test_sla_first_puts_the_urgent_one_on_top(self):
        self.assertEqual(self.get()['tickets'][0]['id'], self.b['id'])

    def test_sla_risk_means_under_an_hour_left_or_overdue(self):
        Ticket.objects.filter(ticket_id=self.a['id']).update(created_at=timezone.now() - timedelta(hours=23, minutes=30))
        data = self.get(filter='risk')
        self.assertEqual([t['id'] for t in data['tickets']], [self.a['id']])
        Ticket.objects.filter(ticket_id=self.b['id']).update(created_at=timezone.now() - timedelta(hours=30))  # overdue, still at risk
        self.assertEqual(self.get()['kpis']['at_risk'], 2)

    def test_source_filter_and_counts(self):
        self.as_(self.anita).post('/api/tickets', {'lead_id': self.lead_a.lead_id, 'subject': 'From agent', 'channel': 'Email'}, format='json')
        data = self.get(source='agent')
        self.assertEqual([t['subject'] for t in data['tickets']], ['From agent'])
        self.assertEqual(data['source_counts']['all'], 3)
        self.assertEqual(data['source_counts']['agent'], 1)

    def test_search(self):
        self.assertEqual([t['subject'] for t in self.get(q='urgent')['tickets']], ['Urgent one'])
        self.assertEqual(len(self.get(q='imran')['tickets']), 2)

    def test_kpis(self):
        self.as_(self.support).post(f"/api/tickets/{self.a['id']}/reply", {'text': 'On it'}, format='json')
        k = self.get()['kpis']
        self.assertEqual((k['open'], k['by_teams']), (2, 2))
        self.assertIsNotNone(k['first_response_minutes'])
        self.assertIsNone(k['csat'])


class AuditTests(TicketTestCase):
    def actions(self):
        return list(AuditEntry.objects.filter(action__startswith='ticket.').order_by('id').values_list('action', flat=True))

    def test_every_step_is_audit_logged(self):
        t = self.make()
        c = self.as_(self.support)
        c.get(f"/api/tickets/{t['id']}")
        c.patch(f"/api/tickets/{t['id']}", {'priority': 'High'}, format='json')
        c.post(f"/api/tickets/{t['id']}/reply", {'text': 'Hello'}, format='json')
        c.post(f"/api/tickets/{t['id']}/convert", {'team': 'Billing'}, format='json')
        c.post(f"/api/tickets/{t['id']}/close")
        c.post(f"/api/tickets/{t['id']}/reopen")
        self.assertEqual(self.actions(), ['ticket.create', 'ticket.view', 'ticket.update', 'ticket.reply', 'ticket.task', 'ticket.close', 'ticket.reopen'])

    def test_update_log_says_what_changed_and_no_log_when_nothing_changed(self):
        t = self.make()
        self.as_(self.support).patch(f"/api/tickets/{t['id']}", {'priority': 'High'}, format='json')
        self.as_(self.support).patch(f"/api/tickets/{t['id']}", {'priority': 'High'}, format='json')
        rows = list(AuditEntry.objects.filter(action='ticket.update').values_list('record', flat=True))
        self.assertEqual(len(rows), 1)
        self.assertIn('priority: Normal → High', rows[0])

    def test_reply_text_is_not_in_the_log(self):
        t = self.make()
        self.as_(self.support).post(f"/api/tickets/{t['id']}/reply", {'text': 'a private reply'}, format='json')
        self.assertFalse(AuditEntry.objects.filter(record__contains='private').exists())
