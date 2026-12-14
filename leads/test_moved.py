from cases import services as case_services
from cases.models import CaseStatus

from .models import Lead
from .test_api import LeadApiTestCase


class MovedLeadTests(LeadApiTestCase):
    """Once an agent sends a lead to Process it is a case: it leaves the agent's Leads list and call queue and counts as Moved to Cases."""

    def leads(self, who):
        return self.as_(who).get('/api/leads').json()

    def move(self, lead, status=CaseStatus.SUBMITTED):
        case, _ = case_services.get_or_create_case(lead, self.anita)
        case.status = status
        case.save(update_fields=['status'])
        return case

    def test_a_lead_with_only_a_shared_link_stays_in_leads(self):
        self.move(self.lead_a, CaseStatus.LINK_SHARED)  # waiting for the client's documents: still the agent's lead
        d = self.leads(self.anita)
        self.assertEqual({r['lead_id'] for r in d['results']}, {self.lead_a.lead_id})
        self.assertEqual(d['counts']['moved'], 0)

    def test_a_lead_sent_to_process_leaves_leads_and_counts_as_moved(self):
        self.move(self.lead_a)
        d = self.leads(self.anita)
        self.assertEqual(d['results'], [])
        self.assertEqual((d['total'], d['counts']['moved'], d['counts']['all']), (0, 1, 0))
        self.assertEqual(self.leads(self.owner)['counts']['moved'], 1)  # the Owner sees the same count, and the lead is not in the Owner's list either
        self.assertNotIn(self.lead_a.lead_id, {r['lead_id'] for r in self.leads(self.owner)['results']})

    def test_every_later_case_stage_counts_as_moved(self):
        for status in (CaseStatus.RETURNED, CaseStatus.CPA_REVIEW, CaseStatus.FILED, CaseStatus.CLOSED):
            lead = Lead.objects.create(name='Moved ' + status, phone='3105550' + str(100 + len(status)), source=self.mt, owner=self.anita)
            self.move(lead, status)
        self.assertEqual(self.leads(self.anita)['counts']['moved'], 4)

    def test_the_agent_still_opens_the_moved_lead_and_its_case(self):
        case = self.move(self.lead_a)
        self.assertEqual(self.as_(self.anita).get(f'/api/leads/{self.lead_a.lead_id}').status_code, 200)
        self.assertEqual(self.as_(self.anita).get(f'/api/cases/{case.case_id}').status_code, 200)

    def test_a_lead_that_has_a_case_is_not_in_the_call_queue(self):
        self.lead_a.status = 'interested'
        self.lead_a.save(update_fields=['status'])
        self.assertEqual(self.as_(self.anita).get('/api/leads/dialer').json()['queue_total'], 1)
        self.move(self.lead_a, CaseStatus.LINK_SHARED)
        self.assertEqual(self.as_(self.anita).get('/api/leads/dialer').json()['queue_total'], 0)
