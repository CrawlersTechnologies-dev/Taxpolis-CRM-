from .models import Lead
from .test_api import LeadApiTestCase


class RemarkFromTheListTests(LeadApiTestCase):
    """The leads list lets people who may add remarks write one right in the row."""

    def rows(self, who, query=''):
        return {r['lead_id']: r for r in self.as_(who).get('/api/leads' + query).json()['results']}

    def test_the_row_says_who_may_add_a_remark(self):
        mine = self.rows(self.anita)[self.lead_a.lead_id]
        self.assertTrue(mine['can']['remark'])
        for who in (self.compliance,):
            row = self.rows(who)[self.lead_a.lead_id]
            self.assertFalse(row['can']['remark'], who.role)

    def test_a_remark_added_from_the_list_shows_in_the_list(self):
        r = self.as_(self.anita).post(f'/api/leads/{self.lead_a.lead_id}/remarks', {'text': 'Client emailed the documents'}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self.rows(self.anita)[self.lead_a.lead_id]['remarks'], 'Client emailed the documents')
        r = self.as_(self.anita).post(f'/api/leads/{self.lead_a.lead_id}/remarks', {'text': 'Called again, will upload tonight'}, format='json')
        self.assertEqual(self.rows(self.anita)[self.lead_a.lead_id]['remarks'], 'Called again, will upload tonight')  # the newest one

    def test_a_blank_or_huge_remark_is_refused(self):
        for text in ('', '   ', 'x' * 1001):
            r = self.as_(self.anita).post(f'/api/leads/{self.lead_a.lead_id}/remarks', {'text': text}, format='json')
            self.assertEqual(r.status_code, 400, len(text))

    def test_people_without_the_right_cannot_add_one(self):
        r = self.as_(self.compliance).post(f'/api/leads/{self.lead_a.lead_id}/remarks', {'text': 'hello'}, format='json')
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.rows(self.anita)[self.lead_a.lead_id]['remarks'], Lead.objects.get(pk=self.lead_a.pk).notes[:160])

    def test_an_agent_cannot_remark_on_another_agents_lead(self):
        r = self.as_(self.anita).post(f'/api/leads/{self.lead_d.lead_id}/remarks', {'text': 'hello'}, format='json')
        self.assertEqual(r.status_code, 404)

    def test_the_owner_can_too(self):
        self.assertTrue(self.rows(self.owner)[self.lead_a.lead_id]['can']['remark'])
