from datetime import timedelta

from django.utils import timezone

from leads.models import Lead, LeadEvent
from leads.test_api import LeadApiTestCase
from messaging.models import ClientMessage

from .models import Warning


class OverviewTests(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        ClientMessage.objects.create(lead=self.lead_a, channel='email', direction='out', subject='Refund', body='We guarantee a refund', by=self.anita)
        LeadEvent.objects.create(lead=self.lead_a, kind='remark', text='Spoke to client, will send W-2', by=self.anita)
        old = timezone.now() - timedelta(hours=30)
        Lead.objects.filter(pk=self.lead_d.pk).update(last_touch_at=old)
        Warning.objects.create(person=self.dev, severity='Warning', category='Other', reason='Please call back leads today', issued_by=self.compliance)

    def agents(self, **params):
        return self.as_(self.compliance).get('/api/compliance/agents', params)

    def test_agent_stats_and_risk_order(self):
        d = self.agents().json()
        by_name = {a['name']: a for a in d['agents']}
        self.assertEqual((by_name['Anita K.']['open'], by_name['Anita K.']['msgs'], by_name['Anita K.']['notes']), (1, 1, 1))
        self.assertEqual((by_name['Dev S.']['untouched'], by_name['Dev S.']['warn'], by_name['Dev S.']['unack']), (1, 1, 1))
        scores = [a['score'] for a in d['agents']]
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertNotIn('Upaad', by_name)

    def test_timeline_for_one_person(self):
        d = self.agents(unit=self.anita.pk).json()
        self.assertEqual(d['selected']['name'], 'Anita K.')
        kinds = {e['kind'] for e in d['events']}
        self.assertEqual(kinds, {'msg', 'call'})
        flagged = next(e for e in d['events'] if e['kind'] == 'msg')
        self.assertEqual(flagged['cls'], 'bad')
        self.assertEqual(self.agents(unit=999999).status_code, 404)

    def test_overview_counts(self):
        k = self.as_(self.compliance).get('/api/compliance/overview').json()['kpis']
        self.assertEqual((k['to_review'], k['untouched'], k['unacknowledged'], k['warnings']), (1, 1, 1, 1))

    def test_others_refused(self):
        for who in (self.anita, self.support, self.cpa):
            self.assertEqual(self.as_(who).get('/api/compliance/agents').status_code, 403)
            self.assertEqual(self.as_(who).get('/api/compliance/overview').status_code, 403)
