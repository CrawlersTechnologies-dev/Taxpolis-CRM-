import tempfile
from pathlib import Path

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings

from accounts.models import Profile, Role
from audit.models import AuditEntry
from cases.models import CaseEvent, CaseStatus
from leads.models import Lead
from signin.tokens import issue_token

from .models import CaseFiling, ReturnCopy
from .tests import FilingTestCase

PDF = b'%PDF-1.7\nTaxpayer Kavita Sharma 123-45-6789\n%%EOF'


@override_settings(PRIVATE_FILES_DIR=Path(tempfile.mkdtemp(prefix='tx-private-')))
class ReturnCopyTests(FilingTestCase):
    """The filed return: staff add the PDF (stored encrypted), the client downloads it from the portal, every download is audited."""

    def setUp(self):
        super().setUp()
        self.case.status = CaseStatus.FILED
        self.case.save()
        CaseFiling.objects.create(case=self.case, filed_by=self.cpa, fed_status='accepted')
        self.kavita = Profile.objects.create(email='kavita@example.com', role=Role.CLIENT, full_name='Kavita Sharma', status='active')

    def auth(self, who):
        return {'HTTP_AUTHORIZATION': 'Bearer ' + (issue_token(who, aal='aal1', amr=['email_otp']) if who.role == Role.CLIENT else issue_token(who))[0]}

    def upload(self, who, data=PDF, name='return.pdf', case=None):
        f = SimpleUploadedFile(name, data, content_type='application/pdf')
        return self.client.post(f'/api/cases/{(case or self.case).case_id}/return-copy', {'file': f}, format='multipart', **self.auth(who))

    def test_the_cpa_on_the_file_adds_it_and_it_is_encrypted_on_disk(self):
        r = self.upload(self.cpa)
        self.assertEqual(r.status_code, 201)
        self.assertEqual((r.json()['available'], r.json()['version'], r.json()['by']), (True, 1, 'Meera Rao'))
        copy = ReturnCopy.objects.get()
        from doclinks import services as store
        raw = (store.folder() / f'{copy.blob}.bin').read_bytes()
        self.assertNotIn(b'123-45-6789', raw)
        self.assertNotIn(b'%PDF', raw)
        self.assertTrue(CaseEvent.objects.filter(case=self.case, kind='filing', text__contains='Filed return copy added').exists())
        self.assertTrue(AuditEntry.objects.filter(action='return.upload').exists())
        self.assertEqual(self.upload(self.support).json()['version'], 2)  # a new version replaces it

    def test_only_a_real_pdf_of_a_filed_return_by_the_right_people(self):
        self.assertEqual(self.upload(self.cpa, data=b'MZ not a pdf', name='return.pdf').status_code, 400)
        self.assertEqual(self.upload(self.cpa, name='return.exe').status_code, 400)
        self.assertEqual(self.upload(self.cpa, data=b'').status_code, 400)
        self.assertIn(self.upload(self.cpa2).status_code, (403, 404))  # not their file
        for who in (self.agent, self.billing):
            self.assertIn(self.upload(who).status_code, (403, 404))
        self.case.status = CaseStatus.VERIFIED
        self.case.save()
        self.assertEqual(self.upload(self.owner).status_code, 400)  # not filed yet
        self.assertFalse(ReturnCopy.objects.exists())

    def test_staff_download_is_audited(self):
        self.upload(self.cpa)
        r = self.client.get(f'/api/cases/{self.case.case_id}/return-copy/download', **self.auth(self.owner))
        self.assertEqual((r.status_code, r.content, r['Cache-Control'], r['X-Content-Type-Options']), (200, PDF, 'no-store', 'nosniff'))
        self.assertTrue(AuditEntry.objects.filter(action='return.download').exists())
        self.assertEqual(self.client.get(f'/api/cases/{self.case.case_id}/return-copy/download', **self.auth(self.billing)).status_code, 403)

    def test_the_client_sees_the_summary_and_downloads_their_own_copy(self):
        portal = lambda: self.client.get('/api/portal/case', **self.auth(self.kavita)).json()['cases'][0]['filed']
        f = portal()
        self.assertEqual((f['taxpayer'], f['ssn_last4'], f['accepted'], f['prepared_by'], f['copy']['available']), ('Kavita Sharma', '1234', True, 'Meera Rao', False))
        url = f'/api/portal/cases/{self.case.case_id}/return-copy'
        self.assertEqual(self.client.get(url, **self.auth(self.kavita)).status_code, 404)  # not added yet
        self.upload(self.cpa)
        self.assertTrue(portal()['copy']['available'])
        r = self.client.get(url, **self.auth(self.kavita))
        self.assertEqual((r.status_code, r.content), (200, PDF))
        self.assertTrue(AuditEntry.objects.filter(action='portal.return.download').exists())
        self.assertEqual(self.client.get(url, **self.auth(self.owner)).status_code, 403)  # the portal download is for clients

    def test_another_client_cannot_get_it(self):
        self.upload(self.cpa)
        other = Profile.objects.create(email='someone@else.test', role=Role.CLIENT, full_name='Someone Else', status='active')
        Lead.objects.create(lead_id='MT-1801', name='Someone Else', email='someone@else.test', phone='2145550201', source=self.lead.source, owner=self.agent, created_by=self.owner)
        self.assertEqual(self.client.get(f'/api/portal/cases/{self.case.case_id}/return-copy', **self.auth(other)).status_code, 404)

    def test_no_summary_before_filing(self):
        self.case.status = CaseStatus.VERIFIED
        self.case.save()
        self.assertIsNone(self.client.get('/api/portal/case', **self.auth(self.kavita)).json()['cases'][0]['filed'])
