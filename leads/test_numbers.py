from cases.models import Case

from .test_api import LeadApiTestCase


class LeadPageNumbersTests(LeadApiTestCase):
    """The lead page shows the case's file number and old file numbers, so an edit made on the case shows on the lead too."""

    def test_the_lead_carries_its_file_number_and_old_file_numbers(self):
        Case.objects.create(case_id='TX-9000', lead=self.lead_a, agent=self.anita, file_no='TP-0002', old_file_nos='TP-0001, TP-0000', status='link_shared', tax_year=2025)
        c = self.as_(self.owner).get(f'/api/leads/{self.lead_a.lead_id}').json()['case']
        self.assertEqual((c['file_no'], c['old_file_nos']), ('TP-0002', ['TP-0001', 'TP-0000']))
        Case.objects.filter(case_id='TX-9000').update(file_no='TP-0003', old_file_nos='')
        c = self.as_(self.owner).get(f'/api/leads/{self.lead_a.lead_id}').json()['case']
        self.assertEqual((c['file_no'], c['old_file_nos']), ('TP-0003', []))
