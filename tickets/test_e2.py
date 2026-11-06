from datetime import timedelta

from django.core import mail
from django.utils import timezone
from rest_framework.test import APIClient, APITestCase

from accounts.models import Profile, Role
from audit.models import AuditEntry
from cases import services as case_services
from leads.models import Lead, LeadSource
from signin.tokens import issue_token
from work.models import Notification

from . import bookings
from .models import CpaCall, Ticket, TicketCall, TicketMessage


class E2Base(APITestCase):
    def setUp(self):
        mk = lambda e, r, n: Profile.objects.create(email=e, role=r, full_name=n, status='active')
        self.owner = mk('boss@firm.test', Role.OWNER, 'Boss')
        self.support = mk('sam@firm.test', Role.SUPPORT, 'Sam')
        self.agent = mk('anita@firm.test', Role.CALLER, 'Anita K.')
        self.cpa = mk('meera@firm.test', Role.CPA, 'Meera Rao')
        self.cpa2 = mk('suresh@firm.test', Role.CPA, 'Suresh Iyer')
        self.src = LeadSource.objects.get(prefix='MT')

    def call(self, who, method, path, body=None):
        return getattr(APIClient(), method)(path, body or {}, format='json', HTTP_AUTHORIZATION='Bearer ' + issue_token(who)[0])

    def ticket(self, n, priority='Normal', text='Where is my refund?', **kw):
        lead = Lead.objects.create(name=f'Client {n}', email=f'c{n}@example.com', phone=f'46955501{n:02d}', state=kw.pop('state', 'Texas'), source=self.src, owner=self.agent)
        t = Ticket.objects.create(lead=lead, subject=f'Refund question {n}', channel='Portal', category='Refund status', priority=priority, source='client', **kw)
        TicketMessage.objects.create(ticket=t, kind='client', text=text)
        return t


class TicketDialerTests(E2Base):
    def test_not_contacted_and_urgent_come_first_and_the_counts_are_right(self):
        old = self.ticket(1)
        urgent = self.ticket(2, priority='Urgent')
        called = self.ticket(3)
        Ticket.objects.filter(pk=called.pk).update(contacted_at=timezone.now())
        closed = self.ticket(4)
        Ticket.objects.filter(pk=closed.pk).update(status='closed', closed_at=timezone.now())
        d = self.call(self.support, 'get', '/api/tickets/dialer').json()
        self.assertEqual([r['id'] for r in d['queue']], [urgent.ticket_id, old.ticket_id, called.ticket_id])
        self.assertEqual(d['kpis'], {'open': 3, 'not_contacted': 2, 'called_today': 0, 'closed_today': 1})
        r = d['queue'][0]
        self.assertEqual((r['client'], r['text'], r['state'], r['consent']), ('Client 2', 'Where is my refund?', 'Texas', True))
        self.assertIn(r['local']['ok'], (True, False))

    def test_only_support_and_the_owner(self):
        self.ticket(1)
        for who in (self.agent, self.cpa):
            self.assertEqual(self.call(who, 'get', '/api/tickets/dialer').status_code, 403, who.role)
        self.assertEqual(self.call(self.owner, 'get', '/api/tickets/dialer').status_code, 200)

    def test_a_call_is_logged_on_the_ticket_and_marks_it_contacted_only_when_connected(self):
        t = self.ticket(1)
        url = f'/api/tickets/{t.ticket_id}/call'
        self.assertEqual(self.call(self.support, 'post', url, {'outcome': 'Made up'}).status_code, 400)
        self.assertEqual(self.call(self.support, 'post', url, {'outcome': 'No answer', 'notes': 'rang out'}).status_code, 200)
        t.refresh_from_db()
        self.assertIsNone(t.contacted_at)  # still to reach
        d = self.call(self.support, 'get', '/api/tickets/dialer').json()
        self.assertEqual((d['queue'][0]['called'], d['queue'][0]['last_call']['outcome'], d['kpis']['called_today']), (1, 'No answer', 1))
        self.assertEqual(self.call(self.support, 'post', url, {'outcome': 'Connected · needs follow-up', 'duration': 95}).status_code, 200)
        t.refresh_from_db()
        self.assertIsNotNone(t.contacted_at)
        self.assertEqual(TicketCall.objects.filter(ticket=t).count(), 2)
        self.assertTrue(t.messages.filter(text__startswith='Call by Sam · No answer · rang out').exists())
        self.assertTrue(AuditEntry.objects.filter(action='ticket.call').exists())

    def test_resolving_in_the_same_step(self):
        t = self.ticket(1)
        r = self.call(self.support, 'post', f'/api/tickets/{t.ticket_id}/call', {'outcome': 'Connected · issue sorted', 'resolve': True})
        self.assertEqual(r.status_code, 200)
        t.refresh_from_db()
        self.assertEqual(t.status, 'closed')
        self.assertEqual(self.call(self.support, 'get', '/api/tickets/dialer').json()['queue'], [])

    def test_notes_cannot_hold_an_ssn_and_other_roles_cannot_log_calls(self):
        t = self.ticket(1)
        self.assertEqual(self.call(self.support, 'post', f'/api/tickets/{t.ticket_id}/call', {'outcome': 'No answer', 'notes': 'SSN 123-45-6789'}).status_code, 400)
        self.assertEqual(self.call(self.agent, 'post', f'/api/tickets/{t.ticket_id}/call', {'outcome': 'No answer'}).status_code, 403)
        self.assertEqual(TicketCall.objects.count(), 0)

    def test_a_do_not_call_client_is_flagged(self):
        t = self.ticket(1)
        Lead.objects.filter(pk=t.lead.pk).update(consent_call=False)
        self.assertFalse(self.call(self.support, 'get', '/api/tickets/dialer').json()['queue'][0]['consent'])

    def test_support_sees_ticket_leads_and_ticket_dialer_in_its_sidebar(self):
        me = self.call(self.support, 'get', '/api/me').json()
        leads = next(s for s in me['sidebar'] if s['key'] == 'leads')
        self.assertEqual(leads['label'], 'Ticket leads')
        self.assertEqual({i['key']: i['label'] for i in leads['items']}['dialer'], 'Ticket dialer')
        info = self.call(self.support, 'get', '/api/screens/dialer').json() if False else None
        other = self.call(self.agent, 'get', '/api/me').json()
        self.assertEqual(next(s for s in other['sidebar'] if s['key'] == 'leads')['label'], 'Lead management')  # agents keep theirs


class BookingTests(E2Base):
    def setUp(self):
        super().setUp()
        lead = Lead.objects.create(name='Ravi Kumar', email='ravi@example.com', phone='2145550101', source=self.src, owner=self.agent)
        self.case, _ = case_services.get_or_create_case(lead, self.agent, '1040')
        self.slot = bookings.slots()[0][1][0].isoformat()

    def book(self, who=None, **extra):
        return self.call(who or self.support, 'post', '/api/support/calls', {'case': self.case.case_id, 'cpa': self.cpa.pk, 'slot': self.slot, **extra})

    def test_the_slots_are_thursdays_in_central_time_with_the_india_time_beside(self):
        d = self.call(self.support, 'get', '/api/support/calls').json()
        self.assertTrue(d['can_book'])
        day = d['days'][0]
        self.assertIn('Thursday', day['label'])
        self.assertEqual([t['ct'] for t in day['times']][-4:], ['9:00 AM CT', '10:30 AM CT', '12:00 PM CT', '2:00 PM CT'][-len(day['times']):])
        self.assertEqual(len(d['days']) <= 4, True)
        self.assertEqual(sorted(c['name'] for c in d['cpas']), ['Meera Rao', 'Suresh Iyer'])
        nine = next(t for dd in d['days'] for t in dd['times'] if t['ct'] == '9:00 AM CT')
        self.assertIn(nine['ist'], ('7:30 PM IST', '8:30 PM IST'))  # 7:30 in US summer time, 8:30 in winter

    def test_booking_tells_the_cpa_emails_the_client_and_notes_the_case(self):
        r = self.book()
        self.assertEqual(r.status_code, 201, r.content)
        self.assertTrue(r.json()['invite_sent'])
        self.assertEqual(mail.outbox[-1].to, ['ravi@example.com'])
        self.assertTrue(Notification.objects.filter(recipient=self.cpa, text__startswith='Call booked with Ravi Kumar').exists())
        self.assertTrue(self.case.history.filter(text__startswith='CPA call booked with Meera Rao').exists())
        self.assertTrue(AuditEntry.objects.filter(action='cpa_call.book').exists())
        up = self.call(self.support, 'get', '/api/support/calls').json()['upcoming']
        self.assertEqual([u['client'] for u in up], ['Ravi Kumar'])

    def test_one_booking_per_cpa_per_slot_but_another_cpa_is_free(self):
        self.assertEqual(self.book().status_code, 201)
        r = self.book()
        self.assertEqual(r.status_code, 400)
        self.assertIn('already booked', str(r.json()))
        self.assertEqual(self.book(cpa=self.cpa2.pk).status_code, 201)
        taken = next(t for dd in self.call(self.support, 'get', '/api/support/calls').json()['days'] for t in dd['times'] if t['at'] == self.slot)['taken']
        self.assertEqual(sorted(taken), sorted([self.cpa.pk, self.cpa2.pk]))

    def test_only_real_slots_and_real_cpas(self):
        for extra in ({'slot': '2030-01-01T12:00:00+00:00'}, {'slot': 'tomorrow'}, {'slot': '2026-11-06T12:00:00'}, {'cpa': self.agent.pk}, {'cpa': 999999}):
            self.assertEqual(self.book(**extra).status_code, 400, extra)
        self.assertEqual(CpaCall.objects.count(), 0)

    def test_only_support_and_the_owner_book_and_a_cpa_sees_only_their_own(self):
        self.assertEqual(self.book(self.agent).status_code, 403)
        self.assertEqual(self.book(self.cpa).status_code, 403)
        self.assertEqual(self.book(self.owner).status_code, 201)
        mine = self.call(self.cpa, 'get', '/api/support/calls').json()
        self.assertEqual((len(mine['upcoming']), mine['can_book']), (1, False))
        self.assertEqual(self.call(self.cpa2, 'get', '/api/support/calls').json()['upcoming'], [])
        self.assertEqual(self.call(self.agent, 'get', '/api/support/calls').status_code, 403)

    def test_cancelling_frees_the_slot_and_tells_the_cpa(self):
        pk = self.book().json()['id']
        self.assertEqual(self.call(self.agent, 'delete', f'/api/support/calls/{pk}').status_code, 403)
        self.assertEqual(self.call(self.support, 'delete', f'/api/support/calls/{pk}').status_code, 200)
        self.assertTrue(Notification.objects.filter(recipient=self.cpa, text__contains='was cancelled').exists())
        self.assertEqual(self.book().status_code, 201)  # the same slot can be booked again
        self.assertEqual(self.call(self.support, 'delete', f'/api/support/calls/{pk}').status_code, 400)  # already cancelled

    def test_a_case_the_booker_cannot_see_is_refused(self):
        lead = Lead.objects.create(name='Other', email='o@example.com', phone='2145550777', source=self.src)
        other, _ = case_services.get_or_create_case(lead, self.agent, '1040')
        Profile.objects.create(email='dev@firm.test', role=Role.CALLER, full_name='Dev', status='active')
        self.assertEqual(self.call(Profile.objects.get(email='dev@firm.test'), 'post', '/api/support/calls', {'case': other.case_id, 'cpa': self.cpa.pk, 'slot': self.slot}).status_code, 403)
