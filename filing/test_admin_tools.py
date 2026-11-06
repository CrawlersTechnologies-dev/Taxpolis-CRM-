import csv
import io
import json

from audit.models import AuditEntry
from cases.models import Case, CaseStatus
from leads.models import Lead
from work.models import Notification, Task

from .models import CaseFiling
from .tests import FilingTestCase, issue_token


class AdminToolsTestCase(FilingTestCase):
    def get(self, who, path):
        return self.client.get(path, HTTP_AUTHORIZATION='Bearer ' + issue_token(who)[0])

    def send(self, who, path, body):
        return self.client.post(path, body, format='json', HTTP_AUTHORIZATION='Bearer ' + issue_token(who)[0])

    def lead_case(self, n, status, cpa=None, ret='1040'):
        lead = Lead.objects.create(lead_id=f'MT-19{n:02d}', name=f'Client {n}', email=f'c{n}@example.com', phone=f'21455504{n:02d}', source=self.lead.source,
                                   owner=self.agent, created_by=self.owner)
        case = self.make_case(lead, ret, status)
        case.exec_cpa, case.review_cpa = cpa, cpa
        case.save()
        return case


class ReassignTests(AdminToolsTestCase):
    def test_counts_and_open_files_per_cpa(self):
        a = self.lead_case(1, CaseStatus.IN_PROGRESS, self.cpa)
        self.lead_case(2, CaseStatus.CPA_REVIEW, self.cpa2)
        self.lead_case(3, CaseStatus.CLOSED, self.cpa)  # closed files are not open work
        d = self.get(self.owner, f'/api/admin/cpa-files?cpa={self.cpa.pk}').json()
        counts = {c['name']: c['open'] for c in d['cpas']}
        self.assertEqual((counts['Meera Rao'], counts['Suresh Iyer']), (2, 1))  # the VERIFIED case from setUp counts too
        self.assertIn(a.case_id, [f['id'] for f in d['files']])
        self.assertNotIn('Client 3', [f['name'] for f in d['files']])

    def test_move_changes_the_cpa_history_tasks_notifications_and_audit(self):
        c = self.lead_case(1, CaseStatus.IN_PROGRESS, self.cpa)
        Task.objects.create(title='File the return', assignee=self.cpa, lead=c.lead)
        r = self.send(self.owner, '/api/admin/cpa-files/move', {'from': self.cpa.pk, 'to': self.cpa2.pk, 'cases': [c.case_id], 'reason': 'On leave'})
        self.assertEqual((r.status_code, r.json()['moved']), (200, 1), r.content)
        c.refresh_from_db()
        self.assertEqual((c.exec_cpa, c.review_cpa), (self.cpa2, self.cpa))  # after payment only the filing CPA changes
        self.assertTrue(c.history.filter(text='CPA changed from Meera Rao to Suresh Iyer · On leave').exists())
        self.assertTrue(Task.objects.filter(lead=c.lead, assignee=self.cpa2, title='File the return').exists())
        self.assertTrue(Notification.objects.filter(recipient=self.cpa2, text__contains='moved to you').exists())
        self.assertTrue(Notification.objects.filter(recipient=self.cpa, text__contains='moved to Suresh').exists())
        self.assertTrue(AuditEntry.objects.filter(action='admin.cpa_move').exists())

    def test_a_file_still_being_quoted_moves_the_reviewing_cpa_only(self):
        c = self.lead_case(2, CaseStatus.CPA_REVIEW, self.cpa)
        self.send(self.owner, '/api/admin/cpa-files/move', {'from': self.cpa.pk, 'to': self.cpa2.pk, 'cases': [c.case_id], 'reason': 'Workload balance'})
        c.refresh_from_db()
        self.assertEqual(c.review_cpa, self.cpa2)

    def test_bad_requests_are_refused(self):
        c = self.lead_case(1, CaseStatus.IN_PROGRESS, self.cpa)
        send = lambda **b: self.send(self.owner, '/api/admin/cpa-files/move', {'from': self.cpa.pk, 'to': self.cpa2.pk, 'cases': [c.case_id], 'reason': 'On leave', **b}).status_code
        self.assertEqual(send(to=self.cpa.pk), 400)  # same CPA
        self.assertEqual(send(to=self.support.pk), 400)  # not a CPA
        self.assertEqual(send(reason='Because'), 400)
        self.assertEqual(send(cases=[]), 400)
        self.assertEqual(send(cases=['TX-0000']), 400)  # not one of their open files
        self.assertEqual(send(**{'from': self.cpa2.pk, 'to': self.cpa.pk}), 400)  # it is not with the second CPA
        c.refresh_from_db()
        self.assertEqual(c.exec_cpa, self.cpa)

    def test_only_the_owner(self):
        for who in (self.cpa, self.support, self.billing):
            self.assertEqual(self.get(who, '/api/admin/cpa-files').status_code, 403)
            self.assertEqual(self.send(who, '/api/admin/cpa-files/move', {}).status_code, 403)


class ArchiveTests(AdminToolsTestCase):
    def setUp(self):
        super().setUp()
        self.closed = self.lead_case(1, CaseStatus.CLOSED, self.cpa, '1040 + State')
        self.closed.refund_status, self.closed.file_no = 'refund', 'TP-7001'
        self.closed.save()
        CaseFiling.objects.create(case=self.closed, filed_by=self.cpa, method='Paper filing')

    def test_lists_only_closed_files_with_their_record(self):
        rows = self.get(self.owner, '/api/admin/filed-archive').json()['rows']
        self.assertEqual([(r['file_no'], r['name'], r['refund'], r['filed_by'], r['cpa']) for r in rows], [('TP-7001', 'Client 1', 'refund', 'Paper filing', 'Meera Rao')])

    def test_opening_one_file_is_logged_and_shows_only_the_last_four_of_the_ssn(self):
        r = self.get(self.owner, f'/api/admin/filed-archive/{self.closed.case_id}')
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertEqual(d['ssn4'], '0000')
        self.assertNotIn('ssn"', json.dumps(d))
        self.assertTrue(d['docs'])
        self.assertTrue(AuditEntry.objects.filter(action='archive.view').exists())
        self.assertEqual(self.get(self.owner, '/api/admin/filed-archive/TX-0000').status_code, 404)
        self.assertEqual(self.get(self.owner, f'/api/admin/filed-archive/{self.case.case_id}').status_code, 404)  # not closed

    def test_exports_are_files_logged_as_alerts(self):
        r = self.get(self.owner, '/api/admin/filed-archive/export?type=csv')
        self.assertEqual(r.status_code, 200)
        self.assertIn('attachment', r['Content-Disposition'])
        rows = list(csv.reader(io.StringIO(r.content.decode())))
        self.assertEqual((rows[0][0], rows[1][0], rows[1][2], rows[1][9]), ('File no', 'TP-7001', 'Client 1', 'Refund'))
        r = self.get(self.owner, '/api/admin/filed-archive/export?type=json')
        self.assertEqual(json.loads(r.content)[0]['file_no'], 'TP-7001')
        self.assertEqual(self.get(self.owner, '/api/admin/filed-archive/export?type=xml').status_code, 400)
        self.assertEqual(AuditEntry.objects.filter(action='archive.export', result='alert').count(), 2)

    def test_the_archive_exports_to_excel_and_formulas_stay_text(self):
        import xlsxio
        self.closed.lead.name = '=HYPERLINK("http://evil")'
        self.closed.lead.save()
        r = self.get(self.owner, '/api/admin/filed-archive/export?type=xlsx')
        self.assertEqual(r.status_code, 200)
        rows = xlsxio.read_rows(r.content)
        self.assertEqual((rows[0][0], rows[1][0]), ('File no', 'TP-7001'))
        self.assertTrue(rows[1][2].startswith("'=HYPERLINK"))
        self.assertEqual(self.get(self.cpa, '/api/admin/filed-archive/export?type=xlsx').status_code, 403)
        self.assertTrue(AuditEntry.objects.filter(action='archive.export', result='alert').exists())

    def test_csv_cells_cannot_run_as_formulas(self):
        self.closed.lead.name = '=HYPERLINK("http://evil")'
        self.closed.lead.save()
        r = self.get(self.owner, '/api/admin/filed-archive/export?type=csv')
        self.assertIn("'=HYPERLINK", r.content.decode())

    def test_only_the_owner(self):
        for who in (self.cpa, self.support, self.billing, self.agent):
            self.assertEqual(self.get(who, '/api/admin/filed-archive').status_code, 403)
            self.assertEqual(self.get(who, f'/api/admin/filed-archive/{self.closed.case_id}').status_code, 403)
            self.assertEqual(self.get(who, '/api/admin/filed-archive/export?type=csv').status_code, 403)
