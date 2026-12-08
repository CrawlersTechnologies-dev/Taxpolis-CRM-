from django.utils import timezone

from audit.models import AuditEntry
from cases import services as case_services
from cases.models import CaseEvent
from filing.models import IrsDues
from portal.data import ticket_json
from work.models import Notification

from .models import Ticket, TicketCall, TicketMessage
from .test_e2 import E2Base


class TicketLeadsTests(E2Base):
    """Support's Ticket leads: every client with a ticket, the counts on top, and resolving with a note the client sees."""

    def test_open_and_closed_tickets_with_the_counts_on_top(self):
        new = self.ticket(1)
        called = self.ticket(2)
        TicketCall.objects.create(ticket=called, by=self.support, outcome='No answer')
        replied = self.ticket(3)
        TicketMessage.objects.create(ticket=replied, kind='agent', by=self.support, text='Looking into it')
        done = self.ticket(4)
        Ticket.objects.filter(pk=done.pk).update(status='closed', closed_at=timezone.now())
        case, _ = case_services.get_or_create_case(done.lead, self.agent, '1040')
        IrsDues.objects.create(case=case, fed=100)
        d = self.call(self.support, 'get', '/api/tickets/leads').json()
        self.assertEqual(d['kpis'], {'total': 4, 'open': 3, 'not_contacted': 1, 'closed': 1, 'dues': 1})
        rows = {r['id']: r for r in d['rows']}
        self.assertEqual([r['id'] for r in d['rows']][-1], done.ticket_id)  # closed ones last
        self.assertEqual((rows[new.ticket_id]['fresh'], rows[called.ticket_id]['fresh'], rows[replied.ticket_id]['replied']), (True, False, True))
        self.assertEqual(rows[new.ticket_id]['raised_by'], 'Client · Portal')
        self.assertEqual(d['channels'], ['Phone call', 'WhatsApp', 'Email', 'SMS'])
        self.assertEqual(d['me'], self.support.pk)

    def test_only_support_and_the_owner(self):
        for who in (self.agent, self.cpa):
            self.assertEqual(self.call(who, 'get', '/api/tickets/leads').status_code, 403)
        self.assertEqual(self.call(self.owner, 'get', '/api/tickets/leads').status_code, 200)

    def test_resolving_needs_a_note_and_a_channel(self):
        t = self.ticket(1)
        url = f'/api/tickets/{t.ticket_id}/resolve'
        self.assertEqual(self.call(self.support, 'post', url, {'channel': 'Phone call', 'note': 'ok'}).status_code, 400)
        self.assertEqual(self.call(self.support, 'post', url, {'channel': 'Pigeon', 'note': 'Resent the email'}).status_code, 400)
        r = self.call(self.support, 'post', url, {'channel': 'Phone call', 'note': 'Your SSN is 123-45-6789'})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.call(self.agent, 'post', url, {'channel': 'Phone call', 'note': 'Resent the email'}).status_code, 404)  # not their ticket: hidden
        self.assertEqual(Ticket.objects.get(pk=t.pk).status, 'open')

    def test_resolving_closes_the_ticket_and_everyone_sees_the_note(self):
        t = self.ticket(1)
        Ticket.objects.filter(pk=t.pk).update(source='agent', raised_by=self.agent)
        case, _ = case_services.get_or_create_case(t.lead, self.agent, '1040')
        r = self.call(self.support, 'post', f'/api/tickets/{t.ticket_id}/resolve', {'channel': 'WhatsApp', 'note': 'Resent the signing email.'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual((r.json()['status'], r.json()['resolution']['note'], r.json()['resolution']['channel'], r.json()['resolution']['by']),
                         ('closed', 'Resent the signing email.', 'WhatsApp', 'Sam'))
        t.refresh_from_db()
        self.assertIsNotNone(t.first_response_at)
        self.assertTrue(t.messages.filter(kind='agent', text='Resent the signing email.').exists())  # a reply the client sees
        self.assertTrue(CaseEvent.objects.filter(case=case, kind='support', text__contains='Resent the signing email').exists())
        self.assertTrue(Notification.objects.filter(recipient=self.agent, text__contains=f'{t.ticket_id} (Client 1) was resolved by Sam').exists())
        self.assertTrue(AuditEntry.objects.filter(action='ticket.resolve').exists())
        self.assertEqual(ticket_json(t)['resolution']['note'], 'Resent the signing email.')  # the client's portal
        self.assertEqual(self.call(self.support, 'post', f'/api/tickets/{t.ticket_id}/resolve', {'channel': 'Email', 'note': 'Again please'}).status_code, 400)
        # reopening clears it
        self.call(self.support, 'post', f'/api/tickets/{t.ticket_id}/reopen')
        t.refresh_from_db()
        self.assertEqual((t.status, t.resolution, t.resolved_by), ('open', '', None))
        self.assertIsNone(ticket_json(t)['resolution'])

    def test_a_ticket_without_a_case_or_a_staff_raiser_still_resolves(self):
        t = self.ticket(1)
        r = self.call(self.owner, 'post', f'/api/tickets/{t.ticket_id}/resolve', {'channel': 'Email', 'note': 'Refund is on the way.'})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Notification.objects.exists())
