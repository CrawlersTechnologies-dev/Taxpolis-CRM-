from filing.models import PastFile
from leads.models import Lead

from .models import Case, CaseStatus
from .test_take import UnassignedCpaFileTests


class OldFileStaffTests(UnassignedCpaFileTests):
    """A linked old file shows who handled the client that year (agent and CPA)."""

    def setUp(self):
        super().setUp()
        lead = Lead.objects.create(lead_id='MT-2400', name='Priya N', email='p@example.com', phone='2145550111', source=self.case.lead.source, owner=self.agent, created_by=self.owner)
        Case.objects.create(case_id='TX-2400', lead=lead, tax_year=self.case.tax_year - 1, status=CaseStatus.CLOSED, file_no='TP-0500', agent=self.agent, exec_cpa=self.suresh)
        PastFile.objects.create(file_no='TP-0100', name='Priya N', year=self.case.tax_year - 2, agent_name='Dev S.', file_type='Itemized', refund='refund')

    def info(self, who):
        return self.call(who, 'get', f'/api/cases/{self.id}/file-info').json()

    def test_linked_old_files_show_the_staff_who_handled_them(self):
        r = self.call(self.process, 'post', f'/api/cases/{self.id}/file-info', {'old_files': ['TP-0500', 'TP-0100']})
        self.assertEqual(r.status_code, 200)
        h = {x['fileNo']: x for x in self.info(self.meera)['history']}
        self.assertEqual((h['TP-0500']['agent'], h['TP-0500']['cpa']), ('Anita K.', 'Suresh Iyer'))
        self.assertEqual((h['TP-0100']['agent'], h['TP-0100']['fileTypes']), ('Dev S.', ['Itemized']))

    def test_process_can_add_old_numbers_that_are_not_in_the_crm(self):
        r = self.call(self.process, 'post', f'/api/cases/{self.id}/file-info', {'old_files': ['tp-0379']})
        self.assertEqual(r.json()['old_file_nos'], ['TP-0379'])
        self.assertEqual(self.call(self.process, 'post', f'/api/cases/{self.id}/file-info', {'old_files': ['??']}).status_code, 400)
