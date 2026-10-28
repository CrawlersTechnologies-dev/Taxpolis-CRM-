from datetime import timedelta

from django.utils import timezone

from leads.models import Lead
from leads.test_api import LeadApiTestCase
from messaging.models import ClientMessage
from tickets.models import Ticket


def age(lead, **kw):
    t = timezone.now() - timedelta(**kw)
    Lead.objects.filter(pk=lead.pk).update(last_touch_at=t, created_at=t)


class LeadWatchTests(LeadApiTestCase):
    def watch(self, who=None, **params):
        return (self.as_(who or self.compliance)).get('/api/compliance/lead-watch', params)

    def counts(self, **params):
        return {g['key']: g['count'] for g in self.watch(**params).json()['groups']}

    def test_groups_are_computed_from_the_leads(self):
        age(self.lead_d, hours=30)  # assigned to Dev, new, not touched for 30 hours
        age(self.lead_new, hours=5)  # nobody owns it
        c = self.counts()
        self.assertEqual((c['untouched'], c['unas'], c['cb']), (1, 1, 0))
        Lead.objects.filter(pk=self.lead_a.pk).update(status='callback', callback_at=timezone.now() - timedelta(hours=3))
        self.assertEqual(self.counts()['cb'], 1)

    def test_lists_a_group_with_owner_totals(self):
        age(self.lead_d, hours=30)
        d = self.watch(group='untouched').json()
        self.assertEqual([r['lead_id'] for r in d['rows']], [self.lead_d.lead_id])
        self.assertEqual(d['by_owner'][0]['name'], 'Dev S.')

    def test_others_refused(self):
        for who in (self.anita, self.support, self.cpa):
            self.assertEqual(self.watch(who).status_code, 403)


class ResponseSlaTests(LeadApiTestCase):
    def sla(self, who=None):
        return self.as_(who or self.compliance).get('/api/compliance/response-sla')

    def test_unanswered_message_is_overdue_until_staff_reply(self):
        m = ClientMessage.objects.create(lead=self.lead_a, channel='whatsapp', direction='in', body='Any update?')
        ClientMessage.objects.filter(pk=m.pk).update(at=timezone.now() - timedelta(hours=3))
        d = self.sla().json()
        self.assertEqual([i['state'] for i in d['items']], ['breach'])
        self.assertEqual(d['kpis']['breach'], 1)
        ClientMessage.objects.create(lead=self.lead_a, channel='whatsapp', direction='out', body='Yes, working on it', by=self.anita)
        self.assertEqual(self.sla().json()['items'], [])

    def test_email_gets_four_hours_and_tickets_count(self):
        m = ClientMessage.objects.create(lead=self.lead_a, channel='email', direction='in', body='Hello')
        ClientMessage.objects.filter(pk=m.pk).update(at=timezone.now() - timedelta(hours=3))
        t = Ticket.objects.create(lead=self.lead_a, subject='Refund?', source='client', priority='Urgent')
        Ticket.objects.filter(pk=t.pk).update(created_at=timezone.now() - timedelta(hours=5))
        items = {i['channel']: i for i in self.sla().json()['items']}
        self.assertEqual(items['Email']['state'], 'risk')
        self.assertEqual(items['Ticket']['state'], 'breach')

    def test_others_refused(self):
        for who in (self.anita, self.support):
            self.assertEqual(self.sla(who).status_code, 403)
