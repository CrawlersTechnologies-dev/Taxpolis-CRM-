from messaging.testutil import give_mailboxes
"""Files the CPA attaches to the estimate, sent by Billing with the estimate email; and the Owner's extra return kinds."""
import shutil
import tempfile
from unittest import mock

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings

from .test_estimate import EstimateBase

PDF = b'%PDF-1.4 a small test pdf'


class EstimateFileTests(EstimateBase):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.files_url = f'/api/cases/{self.case.case_id}/estimate/files'
        give_mailboxes(self)  # client emails go only from the sender's own mailbox

    def upload(self, who, data=PDF, name='workings.pdf'):
        from signin.tokens import issue_token
        return self.client.post(self.files_url, {'file': SimpleUploadedFile(name, data)}, format='multipart', HTTP_AUTHORIZATION='Bearer ' + issue_token(who)[0])

    def test_the_cpa_adds_a_pdf_billing_opens_it_and_sends_it_with_the_estimate(self):
        with override_settings(PRIVATE_FILES_DIR=self.tmp):
            self.assertEqual(self.upload(self.cpa).status_code, 201)
            self.assertEqual(self.upload(self.cpa, b'MZ not a pdf', 'evil.pdf').status_code, 400)
            self.assertEqual(self.upload(self.billing).status_code, 403)
            self.send()  # the estimate goes to Billing
            est = self.call(self.billing, 'get', f'/api/cases/{self.case.case_id}').json()['est']
            self.assertEqual([f['name'] for f in est['files']['files']], ['workings.pdf'])
            fid = est['files']['files'][0]['id']
            r = self.call(self.billing, 'get', f'{self.files_url}/{fid}')
            self.assertEqual((r.status_code, r.content), (200, PDF))
            self.assertEqual(self.call(self.agent, 'get', f'{self.files_url}/{fid}').status_code, 403)
            on = {c: {'connected': True, 'name': c, 'account': ''} for c in ('email', 'whatsapp', 'sms')}
            with mock.patch('messaging.services.channel_status', return_value=on):
                mail.outbox.clear()
                r = self.call(self.billing, 'post', f'/api/cases/{self.case.case_id}/estimate/send',
                              {'channel': 'email', 'subject': 'Your estimate', 'body': 'Hi, here it is.', 'attach_files': True})
            self.assertEqual(r.status_code, 200, r.content)
            self.assertEqual([a[0] for a in mail.outbox[-1].attachments], ['workings.pdf'])


class ReturnKindTests(EstimateBase):
    def test_the_owner_adds_a_kind_and_the_file_can_use_it(self):
        r = self.call(self.owner, 'put', '/api/admin/case-rules', {'return_kinds': [{'code': 'nec', 'label': '1099-NEC filing'}]})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertIn({'code': 'NEC', 'label': '1099-NEC filing'}, r.json()['return_kinds'])
        self.assertEqual(self.call(self.owner, 'put', '/api/admin/case-rules', {'return_kinds': [{'code': 'REG', 'label': 'again'}]}).status_code, 400)
        url = f'/api/cases/{self.case.case_id}/file-info'
        self.assertEqual(self.call(self.owner, 'post', url, {'return_kind': 'NEC'}).json()['return_kind'], 'NEC')
        self.assertEqual(self.call(self.owner, 'post', url, {'return_kind': 'XYZ'}).status_code, 400)
