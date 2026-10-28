import re
import tempfile
from datetime import timedelta
from pathlib import Path

from django.core import mail
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from audit.models import AuditEntry
from cases.models import Case, CaseDocument
from leads.test_api import LeadApiTestCase

from .models import DocLink, StoredFile

PDF = b'%PDF-1.4\n1 0 obj\n<<>>\nendobj\n' + b'x' * 200
PNG = b'\x89PNG\r\n\x1a\n' + b'y' * 100
JPG = b'\xff\xd8\xff\xe0' + b'z' * 100


@override_settings(PRIVATE_FILES_DIR=Path(tempfile.mkdtemp(prefix='tx-private-')))
class DocLinkTests(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()  # the upload page is rate-limited per address
        self.case = Case.objects.create(case_id='TX-9300', lead=self.lead_a, agent=self.anita, ref_code='abc', status='link_shared')
        self.w2 = CaseDocument.objects.create(case=self.case, name='W-2')
        self.passport = CaseDocument.objects.create(case=self.case, name='Passport')
        self.public = APIClient()

    def make(self, who=None):
        r = self.as_(who or self.anita).post(f'/api/cases/{self.case.case_id}/doc-link', {}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        return r.json()

    def token(self, url):
        return re.search(r'upload=(\S+)', url).group(1)

    def up(self, token, doc, data=PDF, name='w2.pdf'):
        return self.public.post(f'/api/upload/{token}/docs/{doc.pk}', {'file': SimpleUploadedFile(name, data)}, format='multipart')

    def test_agent_makes_a_link_the_secret_is_only_hashed_and_a_new_link_retires_the_old(self):
        first = self.make()
        self.assertTrue(first['live'])
        self.assertNotIn(self.token(first['url']).split('.')[1], str(DocLink.objects.values()))
        second = self.make()
        self.assertEqual(self.public.get('/api/upload/' + self.token(first['url'])).status_code, 410)
        self.assertEqual(self.public.get('/api/upload/' + self.token(second['url'])).status_code, 200)
        self.assertEqual(AuditEntry.objects.filter(action='doclink.create').count(), 2)

    def test_only_the_right_people_can_make_a_link(self):
        for who in (self.dev, self.cpa, self.compliance):  # not this agent's case, or no link right
            self.assertIn(self.as_(who).post(f'/api/cases/{self.case.case_id}/doc-link', {}, format='json').status_code, (403, 404))
        self.assertEqual(DocLink.objects.count(), 0)
        self.assertEqual(self.as_(self.owner).post(f'/api/cases/{self.case.case_id}/doc-link', {}, format='json').status_code, 201)

    def test_public_page_shows_only_what_the_client_needs(self):
        t = self.token(self.make()['url'])
        d = self.public.get('/api/upload/' + t).json()
        self.assertEqual((d['client'], d['can_upload'], [x['name'] for x in d['docs']]), ('Imran', True, ['W-2', 'Passport']))
        self.assertNotIn('imran@x.com', str(d))
        self.assertEqual(DocLink.objects.get().opens, 1)
        for bad in ('nonsense', 'a.b', f'{DocLink.objects.get().id}.wrongsecret', f'{DocLink.objects.get().id}.'):
            self.assertEqual(self.public.get('/api/upload/' + bad).status_code, 404, bad)

    def test_expired_and_revoked_links_stop_working(self):
        t = self.token(self.make()['url'])
        DocLink.objects.update(expires_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(self.public.get('/api/upload/' + t).status_code, 410)
        t2 = self.token(self.make()['url'])
        self.assertEqual(self.as_(self.anita).delete(f'/api/cases/{self.case.case_id}/doc-link').status_code, 200)
        self.assertEqual(self.public.get('/api/upload/' + t2).status_code, 410)

    def test_upload_is_checked_stored_encrypted_and_versioned(self):
        t = self.token(self.make()['url'])
        r = self.up(t, self.w2)
        self.assertEqual(r.status_code, 200, r.content)
        self.w2.refresh_from_db()
        self.assertEqual((self.w2.status, self.w2.version, self.w2.file, self.w2.via), ('uploaded', 1, 'w2.pdf', 'Document link'))
        blob = StoredFile.objects.get().blob
        on_disk = (Path(self.settings_dir()) / f'{blob}.bin').read_bytes()
        self.assertNotIn(b'%PDF', on_disk)  # encrypted at rest
        self.assertEqual(self.up(t, self.w2, PNG, 'again.png').status_code, 200)  # replacing keeps the old version
        self.assertEqual((CaseDocument.objects.get(pk=self.w2.pk).version, StoredFile.objects.count()), (2, 2))

    def settings_dir(self):
        from django.conf import settings
        return settings.PRIVATE_FILES_DIR

    def test_bad_files_are_refused(self):
        t = self.token(self.make()['url'])
        self.assertEqual(self.up(t, self.w2, b'MZ\x90\x00 not a pdf', 'w2.pdf').status_code, 400)  # name says pdf, bytes say program
        self.assertEqual(self.up(t, self.w2, PDF, 'virus.exe').status_code, 400)
        self.assertEqual(self.up(t, self.w2, PNG, 'photo.pdf').status_code, 400)  # type and name disagree
        self.assertEqual(self.up(t, self.w2, b'', 'empty.pdf').status_code, 400)
        self.assertEqual(self.up(t, self.w2, PDF + b'x' * (10 * 1024 * 1024), 'big.pdf').status_code, 400)
        self.assertEqual(StoredFile.objects.count(), 0)
        d = self.up(t, self.w2, PDF, '../../etc/passwd.pdf')
        self.assertEqual(d.status_code, 200)
        self.assertEqual(StoredFile.objects.get().original_name, 'passwd.pdf')

    def test_cannot_upload_to_another_clients_document_or_after_approval(self):
        other = Case.objects.create(case_id='TX-9301', lead=self.lead_d, ref_code='zzz', status='link_shared')
        theirs = CaseDocument.objects.create(case=other, name='W-2')
        t = self.token(self.make()['url'])
        self.assertEqual(self.up(t, theirs).status_code, 404)
        CaseDocument.objects.filter(pk=self.w2.pk).update(status='approved')
        self.assertEqual(self.up(t, self.w2).status_code, 400)

    def test_submit_needs_every_document_then_moves_the_case_on(self):
        t = self.token(self.make()['url'])
        self.up(t, self.w2)
        self.assertEqual(self.public.post(f'/api/upload/{t}/submit').status_code, 400)  # passport still missing
        self.up(t, self.passport, JPG, 'passport.jpg')
        self.assertEqual(self.public.post(f'/api/upload/{t}/submit').status_code, 200)
        self.case.refresh_from_db()
        self.assertEqual(self.case.status, 'submitted')
        self.assertEqual(self.up(t, self.w2).status_code, 400)  # locked once submitted
        self.assertEqual(self.public.post(f'/api/upload/{t}/submit').status_code, 400)

    def test_staff_download_is_decrypted_audited_and_limited_by_role(self):
        t = self.token(self.make()['url'])
        self.up(t, self.w2)
        url = f'/api/docs/{self.w2.pk}/download'
        r = self.as_(self.anita).get(url)
        self.assertEqual((r.status_code, r.content, r['Content-Type']), (200, PDF, 'application/pdf'))
        self.assertIn('attachment', r['Content-Disposition'])
        self.assertEqual(r['X-Content-Type-Options'], 'nosniff')
        self.assertTrue(AuditEntry.objects.filter(action='doc.download').exists())
        self.assertEqual(self.as_(self.owner).get(url).status_code, 200)
        self.assertEqual(self.as_(self.dev).get(url).status_code, 404)  # another agent's client
        for who in (self.compliance,):
            self.assertEqual(self.as_(who).get(url).status_code, 403)

    def test_a_changed_file_on_disk_is_refused(self):
        t = self.token(self.make()['url'])
        self.up(t, self.w2)
        blob = StoredFile.objects.get().blob
        path = Path(self.settings_dir()) / f'{blob}.bin'
        path.write_bytes(path.read_bytes()[:-5] + b'AAAAA')
        self.assertEqual(self.as_(self.anita).get(f'/api/docs/{self.w2.pk}/download').status_code, 404)
        self.assertTrue(AuditEntry.objects.filter(action='doc.download', result='alert').exists())

    def test_email_the_link_to_the_client_without_keeping_the_secret(self):
        made = self.make()
        r = self.as_(self.anita).post(f'/api/cases/{self.case.case_id}/doc-link/email', {'url': made['url']}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(mail.outbox[0].to, ['imran@x.com'])
        self.assertIn(made['url'], mail.outbox[0].body)
        from messaging.models import ClientMessage
        self.assertNotIn(self.token(made['url']).split('.')[1], ClientMessage.objects.get().body)
        bad = self.as_(self.anita).post(f'/api/cases/{self.case.case_id}/doc-link/email', {'url': made['url'] + 'x'}, format='json')
        self.assertEqual(bad.status_code, 400)

    def test_the_link_is_not_made_after_the_upload_stage(self):
        Case.objects.filter(pk=self.case.pk).update(status='submitted')
        self.assertEqual(self.as_(self.owner).post(f'/api/cases/{self.case.case_id}/doc-link', {}, format='json').status_code, 400)

    def test_the_upload_page_is_rate_limited(self):
        t = self.token(self.make()['url'])
        codes = {self.public.get('/api/upload/' + t).status_code for _ in range(305)}
        self.assertIn(429, codes)
