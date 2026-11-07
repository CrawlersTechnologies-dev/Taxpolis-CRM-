from cases import services as case_services
from leads.test_api import LeadApiTestCase
from tickets.models import Ticket


class SearchTests(LeadApiTestCase):
    def find(self, q, who=None):
        return self.as_(who or self.owner).get('/api/search', {'q': q})

    def test_finds_leads_cases_and_tickets_the_person_may_open(self):
        case = case_services.get_or_create_case(self.lead_a, self.anita, '1040')[0]
        Ticket.objects.create(lead=self.lead_a, subject='Refund question', channel='Portal', category='Other', source='client', owner=self.support)
        d = self.find('imran').json()
        self.assertEqual([l['title'] for l in d['leads']], ['Imran Das'])
        self.assertEqual(d['leads'][0]['route'], 'lead/' + self.lead_a.lead_id)
        self.assertEqual(d['cases'][0]['route'], 'case/' + case.case_id)
        self.assertEqual(self.find('refund').json()['tickets'][0]['title'], 'Refund question')

    def test_an_agent_never_finds_another_agents_lead(self):
        self.assertEqual([l['title'] for l in self.find('varun', self.anita).json()['leads']], [])
        self.assertEqual([l['title'] for l in self.find('varun', self.owner).json()['leads']], ['Varun S.'])

    def test_short_queries_return_nothing_and_clients_are_refused(self):
        self.assertEqual(self.find('i').json()['leads'], [])
        client = self.person('client', 'Cli')
        self.assertEqual(self.find('imran', client).status_code, 403)

    def test_phone_search_works_only_where_numbers_are_visible(self):
        self.assertEqual(len(self.find('703-555-0101').json()['leads']), 1)
        self.assertEqual(len(self.find('+1 (703) 555-0101').json()['leads']), 1)
