from messaging.testutil import give_mailboxes
from django.core import mail
from rest_framework.test import APITestCase

from accounts.models import Profile, Role
from audit.models import AuditEntry
from cases import services as case_services
from cases.models import Case, CaseStatus
from leads.models import Lead, LeadSource
from signin.tokens import issue_token
from work.models import Task

from .models import CaseFiling


class FilingTestCase(APITestCase):
    def setUp(self):
        mk = lambda e, r, n: Profile.objects.create(email=e, role=r, full_name=n, status='active')
        self.owner = mk('owner@filing.test', Role.OWNER, 'Boss')
        self.cpa = mk('meera@filing.test', Role.CPA, 'Meera Rao')
        self.cpa2 = mk('suresh@filing.test', Role.CPA, 'Suresh Iyer')
        self.support = mk('farah@filing.test', Role.SUPPORT, 'Farah S.')
        self.agent = mk('anita@filing.test', Role.CALLER, 'Anita K.')
        self.billing = mk('kiran@filing.test', Role.BILLING, 'Kiran B.')
        source = LeadSource.objects.filter(prefix='MT').first() or LeadSource.objects.create(name='Meta Ads', prefix='MT', next_number=1000)
        self.lead = Lead.objects.create(lead_id='MT-1800', name='Kavita Sharma', email='kavita@example.com', phone='2145550200', source=source, owner=self.agent, created_by=self.owner)
        self.case = self.make_case(self.lead, '1040 + State')

    def make_case(self, lead, ret, status=CaseStatus.VERIFIED):
        from securedata.models import ProtectedDetails
        ProtectedDetails.objects.get_or_create(lead=lead, defaults={'ssn_last4': '1234'})  # an SSN is on file, so filing is not blocked
        case, _ = case_services.get_or_create_case(lead, self.agent, ret)
        case.status, case.exec_cpa, case.file_no = status, self.cpa, f'TP-{lead.pk:04d}'
        case.save()
        return case

    def post(self, who, path, body=None):
        return self.client.post(f'/api/filing/{self.case.case_id}/{path}', body or {}, format='json', HTTP_AUTHORIZATION='Bearer ' + issue_token(who)[0])

    def file(self, who=None, **over):
        body = {'refund_status': 'refund', 'paper': False, 'e_filed': True, 'copy_shared': True, **over}
        return self.post(who or self.cpa, 'file', body)


class FileReturnTests(FilingTestCase):
    def test_cpa_marks_the_return_filed(self):
        r = self.file()
        self.assertEqual(r.status_code, 200, r.content)
        d = r.json()
        self.assertEqual((d['status'], d['refundSt'], d['filing']['by']), ('filed', 'refund', 'E-file'))
        self.assertEqual((d['irs']['fed']['st'], d['irs']['state']['st'], d['irs']['informed']), ('filed', 'filed', []))
        self.assertTrue(Task.objects.filter(lead=self.lead, role=Role.SUPPORT, done=False, title__startswith='Inform the client').exists())
        self.assertTrue(AuditEntry.objects.filter(action='filing.filed').exists())

    def test_no_state_return_means_no_state_status_and_paper_is_recorded(self):
        lead = Lead.objects.create(lead_id='MT-1801', name='Rohit Friend', email='r@example.com', phone='2145550201', source=self.lead.source, owner=self.agent, created_by=self.owner)
        self.case = self.make_case(lead, '1040')
        d = self.file(paper=True, refund_status='due_f').json()
        self.assertEqual((d['irs']['state'], d['filing']['by'], d['refundSt']), (None, 'Paper filing', 'due_f'))

    def test_only_the_assigned_cpa_or_owner_and_only_when_signature_is_verified(self):
        self.assertIn(self.file(self.cpa2).status_code, (403, 404))  # another CPA cannot even see the case
        self.assertEqual(self.file(self.support).status_code, 403)
        self.assertEqual(self.file(self.agent).status_code, 403)
        self.case.status = CaseStatus.ESIGN
        self.case.save()
        self.assertEqual(self.file().status_code, 403)  # not verified yet
        self.case.status = CaseStatus.VERIFIED
        self.case.save()
        self.assertEqual(self.file(self.owner).status_code, 200)
        self.assertEqual(self.file().status_code, 403)  # already filed

    def test_both_confirmations_and_a_valid_refund_status_are_needed(self):
        self.assertEqual(self.file(e_filed=False).status_code, 400)
        self.assertEqual(self.file(copy_shared=False).status_code, 400)
        self.assertEqual(self.file(refund_status='lots').status_code, 400)
        self.assertEqual(self.file(refund_status=None).status_code, 400)
        self.assertFalse(CaseFiling.objects.exists())


class IrsStatusTests(FilingTestCase):
    def setUp(self):
        super().setUp()
        self.file()

    def test_status_moves_and_every_move_is_on_the_case_history(self):
        for part, status in (('fed', 'received'), ('fed', 'accepted'), ('state', 'accepted'), ('fed', 'done')):
            self.assertEqual(self.post(self.cpa, 'irs', {'part': part, 'status': status}).status_code, 200, (part, status))
        f = CaseFiling.objects.get()
        self.assertEqual((f.fed_status, f.state_status), ('done', 'accepted'))
        self.assertTrue(self.case.history.filter(text='Federal return: Refund issued / paid').exists())
        self.assertEqual(self.post(self.support, 'irs', {'part': 'fed', 'status': 'accepted'}).status_code, 200)  # Support may update it too

    def test_rejection_is_an_audit_alert(self):
        self.post(self.cpa, 'irs', {'part': 'fed', 'status': 'rejected'})
        self.assertTrue(AuditEntry.objects.filter(action='filing.irs', result='alert').exists())

    def test_bad_values_and_wrong_people_are_refused(self):
        self.assertEqual(self.post(self.cpa, 'irs', {'part': 'fed', 'status': 'maybe'}).status_code, 400)
        self.assertEqual(self.post(self.cpa, 'irs', {'part': 'county', 'status': 'filed'}).status_code, 400)
        self.assertIn(self.post(self.cpa2, 'irs', {'part': 'fed', 'status': 'received'}).status_code, (403, 404))
        self.assertEqual(self.post(self.agent, 'irs', {'part': 'fed', 'status': 'received'}).status_code, 403)
        self.assertEqual(self.post(self.billing, 'irs', {'part': 'fed', 'status': 'received'}).status_code, 403)

    def test_cannot_update_before_filing_or_a_missing_state_return(self):
        lead = Lead.objects.create(lead_id='MT-1802', name='No State', email='n@example.com', phone='2145550202', source=self.lead.source, owner=self.agent, created_by=self.owner)
        self.case = self.make_case(lead, '1040')
        self.assertEqual(self.post(self.cpa, 'irs', {'part': 'fed', 'status': 'received'}).status_code, 400)  # not filed yet
        self.file()
        self.assertEqual(self.post(self.cpa, 'irs', {'part': 'state', 'status': 'received'}).status_code, 400)  # no state return


class InformClientTests(FilingTestCase):
    def setUp(self):
        super().setUp()
        self.file(refund_status='refund')
        give_mailboxes(self)  # client emails go only from the sender's own mailbox

    def test_support_informs_the_client_and_the_case_closes(self):
        mail.outbox.clear()
        r = self.post(self.support, 'inform')
        self.assertEqual(r.status_code, 200, r.content)
        d = r.json()
        self.assertEqual((d['status'], d['email_sent'], len(d['irs']['informed'])), ('closed', True, 1))
        self.assertIsNotNone(d['closedAt'])
        self.assertEqual(mail.outbox[0].to, ['kavita@example.com'])
        self.assertIn('Refund', mail.outbox[0].body)
        self.assertFalse(Task.objects.filter(lead=self.lead, role=Role.SUPPORT, done=False).exists())
        self.assertTrue(AuditEntry.objects.filter(action='filing.closed').exists())
        self.assertEqual(self.post(self.support, 'inform').status_code, 403)  # already closed

    def test_only_support_or_owner(self):
        for who in (self.cpa, self.agent, self.billing):
            self.assertEqual(self.post(who, 'inform').status_code, 403)
        self.assertEqual(self.post(self.owner, 'inform').status_code, 200)

    def test_a_rejected_return_cannot_be_closed(self):
        self.post(self.cpa, 'irs', {'part': 'state', 'status': 'rejected'})
        r = self.post(self.support, 'inform')
        self.assertEqual(r.status_code, 400)
        self.case.refresh_from_db()
        self.assertEqual(self.case.status, CaseStatus.FILED)
        self.post(self.cpa, 'irs', {'part': 'state', 'status': 'received'})
        self.assertEqual(self.post(self.support, 'inform').status_code, 200)

    def test_a_failed_email_still_closes_and_says_so(self):
        from unittest import mock
        with mock.patch('filing.services.mailer.notice_mail', side_effect=OSError('smtp down')):
            d = self.post(self.support, 'inform').json()
        self.assertEqual((d['status'], d['email_sent']), ('closed', False))
        self.assertIn('could not be sent', self.case.history.order_by('-at', '-id').first().text)

    def test_cannot_inform_before_filing(self):
        lead = Lead.objects.create(lead_id='MT-1803', name='Early Bird', email='e@example.com', phone='2145550203', source=self.lead.source, owner=self.agent, created_by=self.owner)
        self.case = self.make_case(lead, '1040')
        self.assertEqual(self.post(self.support, 'inform').status_code, 403)
