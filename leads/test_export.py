"""Client, 2 Jan 2027: download the leads a filter shows (e.g. Lost) as Excel."""
import io

from openpyxl import load_workbook

from audit.models import AuditEntry

from .models import Lead, Status
from .test_api import LeadApiTestCase


class LeadExportTests(LeadApiTestCase):
    def sheet(self, who, params):
        r = self.as_(who).get('/api/leads', {**params, 'export': 'xlsx'})
        self.assertEqual(r.status_code, 200, r.content[:200])
        return [list(row) for row in load_workbook(io.BytesIO(r.content)).active.iter_rows(values_only=True)]

    def test_the_filtered_lost_leads_download_as_excel(self):
        Lead.objects.filter(pk=self.lead_d.pk).update(status=Status.WRONG)
        Lead.objects.filter(pk=self.lead_new.pk).update(status=Status.NOT_INTERESTED)
        rows = self.sheet(self.owner, {'status': 'lost'})
        self.assertEqual(rows[0][:4], ['Lead ID', 'File no', 'Name', 'Mobile'])
        self.assertEqual({r[2] for r in rows[1:]}, {'Varun S.', 'Pooja N.'})
        self.assertIn('Wrong number', {r[8] for r in rows[1:]})
        self.assertTrue(AuditEntry.objects.filter(action='lead.export').exists())
        active = self.sheet(self.owner, {})
        self.assertNotIn('Varun S.', {r[2] for r in active[1:]})  # no status filter: the active list only

    def test_only_people_who_assign_can_download(self):
        self.assertEqual(self.as_(self.anita).get('/api/leads', {'export': 'xlsx'}).status_code, 403)
