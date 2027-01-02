from messaging.testutil import give_mailboxes
from cases.models import current_tax_year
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
from questionnaire.models import Questionnaire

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
        Questionnaire.objects.create(case=self.case, complete=True)  # submitting needs the questionnaire done
        self.public = APIClient()
        give_mailboxes(self)  # client emails go only from the sender's own mailbox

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

    def test_making_a_new_link_while_one_is_live_is_recorded_so_it_is_never_silent(self):
        self.make()
        self.assertFalse(self.case.history.filter(kind='link', text__contains='earlier link stopped').exists())  # the first link replaced nothing
        self.make()
        self.assertTrue(self.case.history.filter(kind='link', text__contains='earlier link stopped working').exists())
        self.assertTrue(AuditEntry.objects.filter(action='doclink.create', event__contains='earlier link stopped working').exists())
        self.as_(self.anita).delete(f'/api/cases/{self.case.case_id}/doc-link')  # turned off: the next one replaces nothing a client can still use
        self.make()
        self.assertEqual(self.case.history.filter(text__contains='earlier link stopped working').count(), 1)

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
        from visibility.models import Rule
        Rule.objects.create(key='flow', data={'link_review': False})  # these tests are about going straight to Process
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


@override_settings(PRIVATE_FILES_DIR=Path(tempfile.mkdtemp(prefix='tx-private-')))
class GenerateLinkFlowTests(LeadApiTestCase):
    """The prototype's flow: pick the documents, make the case and link, then share it and see who sent it how."""

    def setUp(self):
        super().setUp()
        cache.clear()
        self.api = self.as_(self.anita)
        give_mailboxes(self)  # client emails go only from the sender's own mailbox

    def test_the_agent_chooses_the_documents_and_the_case_gets_exactly_those(self):
        r = self.api.post(f'/api/cases/from-lead/{self.lead_a.lead_id}', {'return_type': '1040 + FBAR', 'docs': ['W-2', ' 1099-B  brokerage ', 'w-2', 'Child care receipts', '']}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        case = Case.objects.get(lead=self.lead_a)
        self.assertEqual(list(case.docs.values_list('name', flat=True)), ['W-2', '1099-B brokerage', 'Child care receipts'])
        self.assertEqual(case.return_type, '1040 + FBAR')

    def test_no_documents_chosen_is_refused_and_no_choice_keeps_the_usual_list(self):
        self.assertEqual(self.api.post(f'/api/cases/from-lead/{self.lead_a.lead_id}', {'docs': []}, format='json').status_code, 400)
        self.assertEqual(self.api.post(f'/api/cases/from-lead/{self.lead_a.lead_id}', {'docs': 'W-2'}, format='json').status_code, 400)
        self.assertFalse(Case.objects.exists())
        self.assertEqual(self.api.post(f'/api/cases/from-lead/{self.lead_a.lead_id}', {}, format='json').status_code, 201)
        self.assertIn('W-2', Case.objects.get().docs.values_list('name', flat=True))

    def test_the_link_answer_has_what_the_share_window_needs(self):
        case_id = self.api.post(f'/api/cases/from-lead/{self.lead_a.lead_id}', {'docs': ['W-2']}, format='json').json()['id']
        d = self.api.post(f'/api/cases/{case_id}/doc-link', {}, format='json').json()
        self.assertEqual((d['client_name'], d['agent_name'], d['client_email']), ('Imran Das', 'Anita K.', 'imran@x.com'))
        self.assertTrue(d['client_phone'])
        self.assertEqual(d['shares'], [])

    def test_sharing_is_noted_on_the_case_with_who_and_how(self):
        case_id = self.api.post(f'/api/cases/from-lead/{self.lead_a.lead_id}', {'docs': ['W-2']}, format='json').json()['id']
        made = self.api.post(f'/api/cases/{case_id}/doc-link', {}, format='json').json()
        self.assertEqual(self.api.post(f'/api/cases/{case_id}/doc-link/shared', {'channel': 'Fax'}, format='json').status_code, 400)
        r = self.api.post(f'/api/cases/{case_id}/doc-link/shared', {'channel': 'WhatsApp'}, format='json')
        self.assertEqual(r.json()['shares'], ['Link sent by WhatsApp · Anita K.'])
        self.assertEqual(self.api.post(f'/api/cases/{case_id}/doc-link/shared', {'channel': 'Copy'}, format='json').json()['shares'], ['Link sent by WhatsApp · Anita K.'])  # copying is not sending
        r = self.api.post(f'/api/cases/{case_id}/doc-link/email', {'url': made['url']}, format='json')
        self.assertEqual(r.json()['shares'], ['Link sent by WhatsApp · Anita K.', 'Link sent by Email · Anita K.'])
        self.assertEqual(self.api.get(f'/api/cases/{case_id}/doc-link').json()['shares'][-1], 'Link sent by Email · Anita K.')
        self.assertTrue(AuditEntry.objects.filter(action='doclink.shared').exists())
        self.assertEqual(self.as_(self.dev).post(f'/api/cases/{case_id}/doc-link/shared', {'channel': 'SMS'}, format='json').status_code, 404)

    def test_the_lead_page_knows_its_case_and_how_many_documents_are_in(self):
        self.assertIsNone(self.api.get(f'/api/leads/{self.lead_a.lead_id}').json()['case'])
        case_id = self.api.post(f'/api/cases/from-lead/{self.lead_a.lead_id}', {'docs': ['W-2', 'Passport']}, format='json').json()['id']
        CaseDocument.objects.filter(case__case_id=case_id, name='W-2').update(status='uploaded')
        c = self.api.get(f'/api/leads/{self.lead_a.lead_id}').json()['case']
        self.assertEqual(c, {'id': case_id, 'file_no': '', 'old_file_nos': [], 'status': 'link_shared', 'collecting': True, 'docs_total': 2, 'docs_uploaded': 1})


@override_settings(PRIVATE_FILES_DIR=Path(tempfile.mkdtemp(prefix='tx-private-')))
class ExtraDocumentTests(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.case = Case.objects.create(case_id='TX-9400', lead=self.lead_a, agent=self.anita, ref_code='xyz', status='link_shared')
        self.w2 = CaseDocument.objects.create(case=self.case, name='W-2')
        self.prior = CaseDocument.objects.create(case=self.case, name='Prior-year return', optional=True)
        Questionnaire.objects.create(case=self.case, complete=True)
        self.public = APIClient()
        r = self.as_(self.anita).post(f'/api/cases/{self.case.case_id}/doc-link', {}, format='json')
        self.token = re.search(r'upload=(\S+)', r.json()['url']).group(1)

    def page(self):
        return self.public.get('/api/upload/' + self.token).json()

    def add(self, name):
        return self.public.post(f'/api/upload/{self.token}/docs', {'name': name}, format='json')

    def test_client_adds_a_document_and_it_never_holds_up_submit(self):
        from visibility.models import Rule
        Rule.objects.create(key='flow', data={'link_review': False})  # these tests are about going straight to Process
        r = self.add('  1099-B   brokerage statement ')
        self.assertEqual(r.status_code, 200, r.content)
        added = [d for d in r.json()['docs'] if d['added']]
        self.assertEqual([(d['name'], d['optional'], d['status']) for d in added], [('1099-B brokerage statement', True, 'missing')])
        self.assertEqual(r.json()['needed'], 1)  # only the W-2; the optional ones are not counted
        self.public.post(f'/api/upload/{self.token}/docs/{self.w2.pk}', {'file': SimpleUploadedFile('w2.pdf', PDF)}, format='multipart')
        self.assertEqual(self.page()['needed'], 0)
        self.assertEqual(self.public.post(f'/api/upload/{self.token}/submit').status_code, 200)
        self.case.refresh_from_db()
        self.assertEqual(self.case.status, 'submitted')
        self.assertTrue(self.case.history.filter(text='Client added a document: 1099-B brokerage statement', by_client=True).exists())
        self.assertTrue(AuditEntry.objects.filter(action='doclink.add_doc').exists())

    def test_bad_names_duplicates_and_the_limit_are_refused(self):
        self.assertEqual(self.add('   ').status_code, 400)
        self.assertEqual(self.add('x' * 61).status_code, 400)
        self.assertEqual(self.add('w-2').status_code, 400)  # already on the list
        self.assertEqual(self.add('Prior-year return').status_code, 400)
        for n in range(15):
            self.assertEqual(self.add(f'Extra {n}').status_code, 200)
        self.assertEqual(self.add('One too many').status_code, 400)

    def test_cannot_add_after_submitting_or_with_a_bad_link(self):
        self.public.post(f'/api/upload/{self.token}/docs/{self.w2.pk}', {'file': SimpleUploadedFile('w2.pdf', PDF)}, format='multipart')
        self.public.post(f'/api/upload/{self.token}/submit')
        self.assertEqual(self.add('Late document').status_code, 400)
        self.assertEqual(self.public.post('/api/upload/nope.nope/docs', {'name': 'x'}, format='json').status_code, 404)

    def test_hints_and_optional_flags_reach_the_page(self):
        d = {x['name']: x for x in self.page()['docs']}
        self.assertEqual(d['W-2']['hint'], f'From each employer for {current_tax_year()}. A clear photo or PDF.')
        self.assertTrue(d['Prior-year return']['optional'])
        self.assertIn(str(current_tax_year() - 1), d['Prior-year return']['hint'])

    def test_process_can_approve_with_an_optional_document_still_missing(self):
        from cases import services
        self.w2.status = 'approved'
        self.w2.save()
        self.case.status = 'submitted'
        self.case.save()
        services.approve_case(self.case, self.cpa, self.owner)  # the missing optional prior-year return does not block
        self.case.refresh_from_db()
        self.assertEqual(self.case.status, 'cpa_review')


class LinkReviewTests(DocLinkTests):
    """The client's submission from the link waits for the agent (the Owner's switch, on by default)."""

    def setUp(self):
        super().setUp()
        give_mailboxes(self)  # client emails go only from the sender's own mailbox

    def submit(self):
        t = self.token(self.make()['url'])
        self.up(t, self.w2)
        self.up(t, self.passport, JPG, 'passport.jpg')
        r = self.public.post(f'/api/upload/{t}/submit')
        self.assertEqual(r.status_code, 200, r.content)
        return t

    def test_the_submission_stays_with_the_agent_and_process_does_not_see_it(self):
        from work.models import Notification, Task
        t = self.submit()
        self.case.refresh_from_db()
        self.assertEqual(self.case.status, 'link_shared')
        self.assertIsNotNone(self.case.docs_in_at)
        self.assertEqual(self.case.docs_in_count, 2)
        self.assertTrue(Task.objects.filter(assignee=self.anita, title__startswith='Review documents and send to Process', done=False).exists())
        self.assertTrue(Notification.objects.filter(recipient=self.anita, text__contains='uploaded documents').exists())
        self.assertFalse(Task.objects.filter(title__startswith='Document review').exists())
        self.assertEqual(self.as_(self.anita).get(f'/api/cases/{self.case.case_id}').json()['docsIn']['n'], 2)
        self.assertEqual(self.up(t, self.w2).status_code, 400)  # the client cannot change things while the agent checks
        self.assertEqual(self.public.post(f'/api/upload/{t}/submit').status_code, 400)

    def test_agent_sends_it_to_process_in_one_step(self):
        from work.models import Task
        self.submit()
        r = self.as_(self.anita).post(f'/api/cases/{self.case.case_id}/send-to-process')
        self.assertEqual(r.status_code, 200, r.content)
        self.case.refresh_from_db()
        self.assertEqual((self.case.status, self.case.docs_in_at), ('submitted', None))
        self.assertTrue(Task.objects.filter(title__startswith='Document review').exists())
        self.assertFalse(Task.objects.filter(title__startswith='Review documents and send', done=False).exists())
        self.assertTrue(AuditEntry.objects.filter(action='case.agent_to_process').exists())
        self.assertEqual(self.as_(self.anita).post(f'/api/cases/{self.case.case_id}/send-to-process').status_code, 403)  # it is with Process now

    def test_only_the_agent_on_the_file_or_the_owner_can(self):
        self.submit()
        for who in (self.dev, self.cpa, self.compliance):
            self.assertIn(self.as_(who).post(f'/api/cases/{self.case.case_id}/send-to-process').status_code, (403, 404))
        self.assertEqual(self.as_(self.owner).post(f'/api/cases/{self.case.case_id}/send-to-process').status_code, 200)

    def test_agent_can_let_the_client_send_again(self):
        t = self.submit()
        r = self.as_(self.anita).post(f'/api/cases/{self.case.case_id}/reopen-upload', {'note': 'passport is blurry'}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.case.refresh_from_db()
        self.assertEqual((self.case.status, self.case.docs_in_at), ('link_shared', None))
        self.assertTrue(self.case.history.filter(text__contains='send documents again: passport is blurry').exists())
        self.assertEqual(self.up(t, self.w2).status_code, 200)

    def test_owner_switch_sends_link_documents_straight_to_process(self):
        self.assertEqual(self.as_(self.owner).get('/api/admin/doc-flow').json(), {'link_review': True})
        self.assertEqual(self.as_(self.anita).put('/api/admin/doc-flow', {'link_review': False}, format='json').status_code, 403)
        self.assertEqual(self.as_(self.owner).put('/api/admin/doc-flow', {'link_review': 'no'}, format='json').status_code, 400)
        self.assertEqual(self.as_(self.owner).put('/api/admin/doc-flow', {'link_review': False}, format='json').json(), {'link_review': False})
        self.submit()
        self.case.refresh_from_db()
        self.assertEqual((self.case.status, self.case.docs_in_at), ('submitted', None))
        self.assertTrue(AuditEntry.objects.filter(action='admin.doc_flow').exists())

    def test_without_an_agent_the_owner_is_told(self):
        from work.models import Notification
        t = self.token(self.make()['url'])
        self.case.agent = None
        self.case.save()
        self.up(t, self.w2)
        self.up(t, self.passport, JPG, 'passport.jpg')
        self.assertEqual(self.public.post(f'/api/upload/{t}/submit').status_code, 200)
        self.assertTrue(Notification.objects.filter(recipient=self.owner, text__contains='no agent assigned').exists())
