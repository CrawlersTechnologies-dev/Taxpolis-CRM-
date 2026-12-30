from datetime import timedelta

from django.utils import timezone
from rest_framework.test import APIClient, APITestCase

from accounts.models import Profile, Role
from audit.models import AuditEntry
from cases import services as case_services
from leads.models import Lead, LeadSource
from signin.tokens import issue_token
from tickets.models import Ticket, TicketMessage
from work.models import Notification, Task

from .models import InhouseTicket


class InhouseBase(APITestCase):
    def setUp(self):
        mk = lambda e, r, n: Profile.objects.create(email=e, role=r, full_name=n, status='active')
        self.owner = mk('boss@firm.test', Role.OWNER, 'Boss')
        self.agent = mk('anita@firm.test', Role.CALLER, 'Anita K.')
        self.agent2 = mk('dev@firm.test', Role.CALLER, 'Dev S.')
        self.process = mk('nandini@firm.test', Role.PROCESS, 'Nandini P.')
        self.cpa = mk('meera@firm.test', Role.CPA, 'Meera Rao')
        self.billing = mk('bill@firm.test', Role.BILLING, 'Bill')
        self.billing2 = mk('bill2@firm.test', Role.BILLING, 'Bina')
        self.support = mk('sam@firm.test', Role.SUPPORT, 'Sam')
        self.compliance = mk('comp@firm.test', Role.COMPLIANCE, 'Comp')
        src = LeadSource.objects.get(prefix='MT')
        self.lead = Lead.objects.create(name='Ravi Kumar', email='ravi@example.com', phone='2145550101', source=src, owner=self.agent)
        self.case, _ = case_services.get_or_create_case(self.lead, self.agent, '1040')
        self.case.review_cpa = self.cpa
        self.case.save()

    def call(self, who, method, path, body=None):
        return getattr(APIClient(), method)(path, body or {}, format='json', HTTP_AUTHORIZATION='Bearer ' + issue_token(who)[0])

    def raise_(self, who=None, team='billing', **extra):
        body = {'case_id': self.case.case_id, 'team': team, 'category': 'Payment / dues', 'priority': 'High', 'body': 'Client says they paid by Zelle yesterday.', **extra}
        return self.call(who or self.agent, 'post', '/api/inhouse', body)

    def make(self, who=None, team='billing', **extra):
        r = self.raise_(who, team, **extra)
        self.assertEqual(r.status_code, 201, r.content)
        return r.json()['id']

    def ids(self, who, qs=''):
        return [r['id'] for r in self.call(who, 'get', '/api/inhouse' + qs).json()['rows']]


class RaiseTests(InhouseBase):
    def test_every_staff_role_can_raise_to_another_team(self):
        for who, team in ((self.agent, 'billing'), (self.process, 'cpa'), (self.cpa, 'process'), (self.billing, 'caller'), (self.support, 'billing'), (self.owner, 'cpa')):
            self.assertEqual(self.raise_(who, team).status_code, 201, (who.role, team))
        self.assertEqual(self.raise_(self.compliance, 'billing').status_code, 403)

    def test_the_team_task_notices_case_history_and_audit(self):
        tid = self.make()
        t = InhouseTicket.objects.get(ticket_id=tid)
        self.assertTrue(tid.startswith('IT-'))
        self.assertEqual((t.team, t.status, t.priority), ('billing', 'open', 'High'))
        self.assertAlmostEqual((t.due_at - t.created_at).total_seconds() / 3600, 6, delta=0.1)  # High: 6 hours
        self.assertTrue(Task.objects.filter(role='billing', title__startswith=tid, done=False).exists())
        for who in (self.billing, self.billing2):
            self.assertTrue(Notification.objects.filter(recipient=who, text__contains=f'New in-house ticket {tid}').exists())
        self.assertFalse(Notification.objects.filter(recipient=self.agent).exists())  # the raiser is not told about their own ticket
        self.assertTrue(self.case.history.filter(text__startswith=f'Ticket {tid} raised for Billing by Anita K.').exists())
        self.assertTrue(AuditEntry.objects.filter(action='inhouse.create').exists())

    def test_naming_a_person_assigns_it_and_only_that_person_is_told(self):
        tid = self.make(owner=self.billing.pk)
        self.assertEqual(InhouseTicket.objects.get(ticket_id=tid).owner, self.billing)
        self.assertTrue(Task.objects.filter(assignee=self.billing, title__startswith=tid).exists())
        self.assertFalse(Notification.objects.filter(recipient=self.billing2).exists())
        self.assertEqual(self.raise_(owner=self.cpa.pk).status_code, 400)  # not someone in Billing

    def test_sending_to_the_agent_goes_to_the_agent_on_the_file(self):
        tid = self.make(self.billing, 'caller')
        self.assertEqual(InhouseTicket.objects.get(ticket_id=tid).owner, self.agent)
        self.assertTrue(Notification.objects.filter(recipient=self.agent, text__contains=tid).exists())

    def test_checks(self):
        for extra in ({'team': 'support'}, {'team': 'nobody'}, {'category': 'Gossip'}, {'priority': 'Whenever'}, {'body': 'no'}, {'body': 'My SSN is 123-45-6789 ok'}, {'case_id': 'TX-0000'}):
            kw = dict(extra)
            r = self.call(self.agent, 'post', '/api/inhouse', {'case_id': self.case.case_id, 'team': 'billing', 'category': 'Other', 'body': 'Please check this one.', **kw})
            self.assertIn(r.status_code, (400, 404), extra)
        self.assertEqual(self.raise_(self.billing, 'billing').status_code, 400)  # to your own team
        self.assertEqual(self.raise_(self.agent2).status_code, 404)  # another agent's client: not even visible
        self.assertEqual(InhouseTicket.objects.count(), 0)

    def test_a_lead_without_a_case_works_too(self):
        lead = Lead.objects.create(name='New Lead', phone='2145550999', source=LeadSource.objects.get(prefix='MT'), owner=self.agent)
        r = self.call(self.agent, 'post', '/api/inhouse', {'lead_id': lead.lead_id, 'team': 'process', 'category': 'Documents', 'body': 'Do you have their W-2?'})
        self.assertEqual(r.status_code, 201, r.content)
        self.assertIsNone(InhouseTicket.objects.get().case)


class WorkTests(InhouseBase):
    def test_the_team_takes_replies_and_resolves_and_the_raiser_is_told(self):
        tid = self.make()
        url = f'/api/inhouse/{tid}'
        r = self.call(self.billing, 'post', url, {'status': 'working', 'note': 'Looking into it'})
        self.assertEqual((r.status_code, r.json()['status'], r.json()['owner']['name']), (200, 'working', 'Bill'))  # taking it makes it theirs
        self.assertTrue(Notification.objects.filter(recipient=self.agent, text__contains='being worked on by Bill').exists())
        self.assertEqual(self.call(self.billing, 'post', url, {'status': 'resolved'}).status_code, 400)  # needs a note
        r = self.call(self.billing, 'post', url, {'status': 'resolved', 'note': 'Payment found, invoice marked paid'})
        self.assertEqual((r.status_code, r.json()['status']), (200, 'resolved'))
        t = InhouseTicket.objects.get(ticket_id=tid)
        self.assertEqual((t.closed_by, t.closed_at is not None), (self.billing, True))
        self.assertTrue(Task.objects.get(title__startswith=tid).done)
        self.assertTrue(self.case.history.filter(text__contains=f'Ticket {tid} resolved by Bill').exists())
        self.assertEqual([m['text'] for m in r.json()['messages']][-1], 'Payment found, invoice marked paid')

    def test_only_the_team_works_it_and_the_raiser_can_add_a_note_and_reopen(self):
        tid = self.make()
        url = f'/api/inhouse/{tid}'
        self.assertEqual(self.call(self.agent, 'post', url, {'status': 'resolved', 'note': 'done myself'}).status_code, 403)
        self.assertEqual(self.call(self.cpa, 'post', url, {'note': 'butting in'}).status_code, 404)  # not visible to the CPA at all
        self.assertEqual(self.call(self.agent, 'post', url, {'note': 'Client called again'}).status_code, 200)
        self.assertTrue(Notification.objects.filter(recipient=self.billing, text__contains='added a note on').exists())
        self.call(self.billing, 'post', url, {'status': 'resolved', 'note': 'fixed'})
        r = self.call(self.agent, 'post', url, {'status': 'open', 'note': 'Still not showing'})
        self.assertEqual((r.status_code, r.json()['status']), (200, 'open'))
        self.assertFalse(Task.objects.get(title__startswith=tid).done)
        self.assertTrue(Notification.objects.filter(recipient=self.billing, text__contains='reopened').exists())
        self.assertEqual(self.call(self.agent, 'post', url, {}).status_code, 400)  # nothing changed

    def test_assigning_within_the_team(self):
        tid = self.make()
        url = f'/api/inhouse/{tid}'
        self.assertEqual(self.call(self.billing, 'post', url, {'owner': self.billing2.pk}).status_code, 200)
        self.assertTrue(Notification.objects.filter(recipient=self.billing2, text__contains='assigned to you by Bill').exists())
        self.assertEqual(self.call(self.billing2, 'post', url, {'owner': self.cpa.pk}).status_code, 400)
        self.assertEqual(self.call(self.billing2, 'post', url, {'owner': None}).json()['owner'], None)
        self.assertEqual(self.call(self.billing, 'get', url).status_code, 200)  # unassigned again, so the team's inbox shows it to Bill again

    def test_reminders_are_limited(self):
        tid = self.make()
        url = f'/api/inhouse/{tid}/remind'
        self.assertEqual(self.call(self.billing, 'post', url).status_code, 403)  # only the raiser reminds
        self.assertEqual(self.call(self.agent, 'post', url).status_code, 200)
        self.assertTrue(Notification.objects.filter(recipient=self.billing, text__contains='Reminder from Anita K.').exists())
        self.assertEqual(self.call(self.agent, 'post', url).status_code, 400)  # not again so soon
        InhouseTicket.objects.update(last_reminder_at=timezone.now() - timedelta(hours=5))
        self.assertEqual(self.call(self.agent, 'post', url).status_code, 200)

    def test_overdue_tickets_are_escalated_once(self):
        tid = self.make()
        InhouseTicket.objects.update(due_at=timezone.now() - timedelta(hours=1))
        d = self.call(self.billing, 'get', '/api/inhouse').json()
        self.assertTrue(d['rows'][0]['overdue'])
        for who in (self.billing, self.billing2, self.owner):
            self.assertEqual(Notification.objects.filter(recipient=who, text__startswith=f'Overdue: {tid}').count(), 1, who.role)
        self.call(self.billing, 'get', '/api/inhouse')
        self.assertEqual(Notification.objects.filter(recipient=self.owner, text__startswith='Overdue').count(), 1)  # not repeated

    def test_the_sidebar_count(self):
        self.make()
        self.assertEqual(self.call(self.billing, 'get', '/api/work/badges').json()['inhouse'][0], 1)
        self.assertNotIn('inhouse', self.call(self.agent, 'get', '/api/work/badges').json())  # the raiser has nothing waiting

    def test_the_raiser_sees_a_count_when_their_ticket_is_resolved_until_they_open_the_list(self):
        t = self.make()
        self.call(self.billing, 'post', f'/api/inhouse/{t}', {'status': 'resolved', 'note': 'Done, refund details sent.'})
        self.assertEqual(self.call(self.agent, 'get', '/api/work/badges').json()['inhouse'], [1, 'red'])
        self.call(self.agent, 'get', '/api/inhouse')
        self.assertNotIn('inhouse', self.call(self.agent, 'get', '/api/work/badges').json())


class VisibilityTests(InhouseBase):
    def test_by_default_you_see_what_you_raised_what_was_raised_to_you_and_your_teams_unassigned(self):
        a = self.make(self.agent, 'billing')                    # unassigned, for Billing
        b = self.make(self.agent, 'billing', owner=self.billing.pk)  # assigned to Bill
        c = self.make(self.process, 'cpa')                      # for CPA, nobody has it
        self.assertEqual(sorted(self.ids(self.agent)), sorted([a, b]))          # the ones the agent raised
        self.assertEqual(sorted(self.ids(self.billing)), sorted([a, b]))        # Bill: his own and the team's unassigned one
        self.assertEqual(sorted(self.ids(self.billing2)), [a])                  # Bina: the unassigned team one, not Bill's
        self.assertEqual(self.ids(self.cpa), [c])
        self.assertEqual(self.ids(self.support), [])
        self.assertEqual(sorted(self.ids(self.owner)), sorted([a, b, c]))
        self.assertEqual(self.call(self.billing2, 'get', f'/api/inhouse/{b}').status_code, 404)

    def test_the_owner_can_widen_it_per_role(self):
        a = self.make(self.agent, 'billing', owner=self.billing.pk)
        self.assertEqual(self.ids(self.billing2), [])
        base = {r: 'mine' for r in ('caller', 'process', 'cpa', 'billing', 'support', 'compliance', 'hr')}
        r = self.call(self.owner, 'put', '/api/admin/visibility', {'inhouse': {**base, 'billing': 'team'}})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self.ids(self.billing2), [a])  # everything sent to the team
        self.call(self.owner, 'put', '/api/admin/visibility', {'inhouse': {**base, 'compliance': 'all'}})
        self.assertEqual(self.ids(self.compliance), [a])
        self.assertTrue(AuditEntry.objects.filter(action='admin.visibility', record='inhouse').exists())
        self.assertEqual(self.call(self.owner, 'put', '/api/admin/visibility', {'inhouse': {**base, 'billing': 'everything'}}).status_code, 400)
        self.assertEqual(self.call(self.billing, 'put', '/api/admin/visibility', {'inhouse': base}).status_code, 403)

    def test_the_panel_on_a_case_follows_the_same_rule(self):
        a = self.make(self.agent, 'billing', owner=self.billing.pk)
        get = lambda who, kind='case', ref=None: self.call(who, 'get', f'/api/inhouse/for/{kind}/{ref or self.case.case_id}')
        self.assertEqual([r['id'] for r in get(self.agent).json()['rows']], [a])
        self.assertEqual(get(self.billing2, 'case').status_code, 200)
        self.assertEqual(get(self.process).json()['rows'], [])  # a team member with nothing to do with it sees nothing
        self.assertEqual([r['id'] for r in get(self.agent, 'lead', self.lead.lead_id).json()['rows']], [a])


class SupportSendOnTests(InhouseBase):
    def setUp(self):
        super().setUp()
        self.client_ticket = Ticket.objects.create(lead=self.lead, subject='Where is my refund', channel='Portal', category='Refund status', source='client', owner=self.support)
        TicketMessage.objects.create(ticket=self.client_ticket, kind='client', text='My refund has not arrived, please check.')

    def test_support_sends_a_client_ticket_on_and_the_answer_comes_back(self):
        r = self.call(self.support, 'post', f'/api/tickets/{self.client_ticket.ticket_id}/send-to-team', {'team': 'billing', 'category': 'Payment / dues'})
        self.assertEqual(r.status_code, 201, r.content)
        tid = r.json()['id']
        self.assertEqual(r.json()['from_ticket'], self.client_ticket.ticket_id)
        self.assertIn('From client ticket', r.json()['messages'][0]['text'])
        self.assertTrue(self.client_ticket.messages.filter(text__contains=f'Sent to Billing as {tid}').exists())
        self.call(self.billing, 'post', f'/api/inhouse/{tid}', {'status': 'resolved', 'note': 'The refund was issued on the 3rd.'})
        back = self.client_ticket.messages.order_by('-id').first()
        self.assertIn('Answer from Billing (Bill) on ' + tid, back.text)
        self.assertIn('The refund was issued on the 3rd.', back.text)
        self.assertTrue(Notification.objects.filter(text__contains=f'Billing answered {tid}').exists())

    def test_only_support_can_send_a_client_ticket_on(self):
        for who in (self.agent, self.billing):
            self.assertEqual(self.call(who, 'post', f'/api/tickets/{self.client_ticket.ticket_id}/send-to-team', {'team': 'billing'}).status_code, 403, who.role)


class OwnerHearsEverythingTests(InhouseBase):
    """The client's decision (8 Dec 2026): the Owner gets a bell for every new ticket and every reply, in every team."""

    def owner_bells(self):
        return list(Notification.objects.filter(recipient=self.owner).values_list('text', flat=True))

    def test_a_new_ticket_for_any_team_tells_the_owner_once(self):
        for team in ('billing', 'process', 'cpa'):
            tid = self.make(team=team)
            bells = [b for b in self.owner_bells() if tid in b]
            self.assertEqual(len(bells), 1, bells)
            self.assertIn('New in-house ticket', bells[0])

    def test_every_reply_tells_the_owner_with_the_text(self):
        tid = self.make()
        url = f'/api/inhouse/{tid}'
        self.call(self.billing, 'post', url, {'note': 'Checking the bank statement'})
        self.call(self.agent, 'post', url, {'note': 'Client sent the receipt too'})
        self.call(self.billing, 'post', url, {'status': 'resolved', 'note': 'Payment found'})
        bells = [b for b in self.owner_bells() if tid in b and 'New in-house' not in b]
        self.assertEqual(len(bells), 3, bells)
        self.assertTrue(any('Checking the bank statement' in b for b in bells))
        self.assertTrue(any('resolved by Bill: Payment found' in b for b in bells))

    def test_the_owner_is_not_told_about_their_own_ticket_or_reply_and_not_twice(self):
        tid = self.make(who=self.owner)
        self.assertEqual([b for b in self.owner_bells() if tid in b], [])
        self.call(self.owner, 'post', f'/api/inhouse/{tid}', {'note': 'Any news?'})
        self.assertEqual([b for b in self.owner_bells() if tid in b], [])
        self.call(self.billing, 'post', f'/api/inhouse/{tid}', {'note': 'Yes, found it'})
        self.assertEqual(len([b for b in self.owner_bells() if tid in b]), 1)  # the "replied on your ticket" bell only

    def test_a_status_change_without_a_reply_does_not_ring(self):
        tid = self.make()
        before = len(self.owner_bells())
        self.call(self.billing, 'post', f'/api/inhouse/{tid}', {'status': 'working'})
        self.assertEqual(len(self.owner_bells()), before)
