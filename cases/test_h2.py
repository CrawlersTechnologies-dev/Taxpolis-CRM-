from datetime import timedelta

from audit.models import AuditEntry
from leads.models import Lead
from leads.test_api import LeadApiTestCase

from . import services
from .models import Case, CaseEvent, current_tax_year


class FileNumberTests(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        self.case = services.get_or_create_case(self.lead_a, self.anita, '1040')[0]
        Case.objects.filter(pk=self.case.pk).update(file_no='TP-0100', review_cpa=self.cpa, status='cpa_review')
        self.url = f'/api/cases/{self.case.case_id}/file-info'

    def fix(self, no, who=None):
        return self.as_(who or self.process).post(self.url, {'file_no': no}, format='json')

    def test_process_corrects_a_mistyped_number_and_it_is_logged(self):
        r = self.fix('tp-0110')
        self.assertEqual((r.status_code, r.json()['file_no']), (200, 'TP-0110'))
        self.assertTrue(CaseEvent.objects.filter(case=self.case, text__contains='corrected from TP-0100 to TP-0110').exists())
        self.assertTrue(AuditEntry.objects.filter(action='case.file_no').exists())

    def test_bad_or_used_numbers_are_refused(self):
        other = Lead.objects.create(name='Other', phone='3105550122', source=self.mt, owner=self.dev)
        o = services.get_or_create_case(other, self.dev, '1040')[0]
        Case.objects.filter(pk=o.pk).update(file_no='TP-0200')
        self.assertEqual(self.fix('TP-0200').status_code, 400)
        self.assertEqual(self.fix('!!').status_code, 400)
        self.assertEqual(self.fix('').status_code, 400)
        self.case.refresh_from_db()
        self.assertEqual(self.case.file_no, 'TP-0100')

    def test_the_new_number_is_dropped_from_the_old_list(self):
        Case.objects.filter(pk=self.case.pk).update(old_file_nos='TP-0110,TP-0050')
        self.fix('TP-0110')
        self.case.refresh_from_db()
        self.assertEqual(self.case.old_file_nos, 'TP-0050')

    def test_who_may_correct_it(self):
        self.assertEqual(self.fix('TP-0111', self.cpa).status_code, 200)          # the CPA on this file
        self.assertEqual(self.fix('TP-0112', self.anita).status_code, 403)        # the agent
        self.assertEqual(self.fix('TP-0113', self.support).status_code, 403)
        Case.objects.filter(pk=self.case.pk).update(status='closed')
        self.assertIn(self.fix('TP-0114', self.process).status_code, (403, 404))  # closed: Owner only
        self.assertEqual(self.fix('TP-0114', self.owner).status_code, 200)

    def test_old_file_numbers_can_still_be_edited_on_a_closed_file_by_the_owner(self):
        Case.objects.filter(pk=self.case.pk).update(status='closed')
        r = self.as_(self.owner).post(self.url, {'old_files': ['tp-0010', 'TP-0010', 'TP-0011']}, format='json')
        self.assertEqual(r.json()['old_file_nos'], ['TP-0010', 'TP-0011'])

    def test_previous_year_file_is_given_separately(self):
        old_lead = Lead.objects.create(name='Imran Das', phone='+1 (703) 555-0101', source=self.mt, owner=self.dev)
        old = services.get_or_create_case(old_lead, self.dev, '1040')[0]
        Case.objects.filter(pk=old.pk).update(tax_year=current_tax_year() - 1, file_no='TP-0010', status='closed')
        Case.objects.filter(pk=self.case.pk).update(old_file_nos='TP-0010')
        d = self.as_(self.process).get(self.url).json()
        self.assertEqual((d['file_no'], d['previous']['fileNo'], d['previous']['year']), ('TP-0100', 'TP-0010', current_tax_year() - 1))
