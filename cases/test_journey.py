from rest_framework.test import APITestCase

from accounts.models import Profile, Role
from leads.models import LeadSource
from signin.tokens import issue_token

from .models import Case, CaseStatus


class WholeJourneyTests(APITestCase):
    """One client from a new lead to a closed case, every step done through the API by the role that owns it."""

    def setUp(self):
        mk = lambda e, r, n: Profile.objects.create(email=e, role=r, full_name=n, status='active')
        self.owner = mk('boss@firm.test', Role.OWNER, 'Boss')
        self.agent = mk('anita@firm.test', Role.CALLER, 'Anita K.')
        self.process = mk('nandini@firm.test', Role.PROCESS, 'Nandini P.')
        self.cpa = mk('meera@firm.test', Role.CPA, 'Meera Rao')
        self.billing = mk('kiran@firm.test', Role.BILLING, 'Kiran B.')
        self.support = mk('farah@firm.test', Role.SUPPORT, 'Farah S.')
        LeadSource.objects.get_or_create(prefix='MT', defaults={'name': 'Meta Ads', 'next_number': 1000})

    def api(self, who, method, path, body=None):
        r = getattr(self.client, method)('/api' + path, body or {}, format='json', HTTP_AUTHORIZATION='Bearer ' + issue_token(who)[0])
        return r

    def ok(self, who, method, path, body=None, code=(200, 201)):
        r = self.api(who, method, path, body)
        self.assertIn(r.status_code, code, f'{who.role} {method} {path} -> {r.status_code} {r.content[:300]}')
        return r.json() if r.content else {}

    def test_a_client_goes_from_lead_to_closed_case(self):
        lead = self.ok(self.owner, 'post', '/leads', {'name': 'Journey Client', 'phone': '4155550142', 'email': 'journey@example.com', 'visa': 'H1B', 'state': 'California', 'source': 'MT', 'owner': self.agent.pk})
        lead_id = lead['lead_id'] if 'lead_id' in lead else lead['id']
        from securedata.models import ProtectedDetails
        from leads.models import Lead
        ProtectedDetails.objects.create(lead=Lead.objects.get(lead_id=lead_id), ssn_last4='4321')  # an SSN is on file
        case = self.ok(self.agent, 'post', f'/cases/from-lead/{lead_id}', {'return_type': 'Federal + State'})
        cid = case['id']
        self.assertEqual(case['status'], 'link_shared')
        self.ok(self.agent, 'post', f'/cases/{cid}/external-docs')                        # the documents arrived
        self.assertEqual(self.ok(self.agent, 'get', f'/cases/{cid}')['status'], 'submitted')
        self.ok(self.process, 'post', f'/cases/{cid}/docs/approve-all')
        d = self.ok(self.process, 'post', f'/cases/{cid}/approve', {'cpa': self.cpa.pk, 'file_no': 'TP-7001', 'old_files': ['TP-0100']})
        self.assertEqual((d['status'], d['oldFileNos']), ('cpa_review', ['TP-0100']))
        self.assertIn(cid, [c['id'] for c in self.ok(self.cpa, 'get', '/cases')['results']])
        d = self.ok(self.cpa, 'post', f'/cases/{cid}/quote', {'lines': [{'svc': 'Federal 1040', 'amt': 220}, {'svc': 'State return', 'amt': 90}], 'note': 'Standard'})
        self.assertEqual(d['status'], 'billing')
        self.ok(self.billing, 'post', f'/cases/{cid}/billing-note', {'disposition': 'estsent', 'remark': 'Sent the estimate'})
        d = self.ok(self.billing, 'post', f'/cases/{cid}/invoice', {'discount': 0, 'channel': 'Email + portal'})
        self.assertEqual(d['status'], 'invoiced')
        d = self.ok(self.billing, 'post', f'/cases/{cid}/payments', {'amount': d['invoice']['fee'], 'method': 'Zelle'})
        self.assertEqual(d['status'], 'paid')
        d = self.ok(self.billing, 'post', f'/cases/{cid}/confirm-payment', {'cpa': self.cpa.pk})
        self.assertEqual(d['status'], 'in_progress')
        self.ok(self.cpa, 'post', f'/esign/{cid}/start', {'summary': 'Federal and state refund', 'instructions': 'Sign Form 8879'})
        self.assertEqual(self.ok(self.cpa, 'get', f'/cases/{cid}')['status'], 'esign')
        self.ok(self.support, 'post', f'/esign/{cid}/contact', {'channel': 'Phone call', 'note': 'Client will sign today'})
        self.ok(self.support, 'post', f'/esign/{cid}/signed', {'name': 'Journey Client', 'via': 'Email'})
        self.ok(self.support, 'post', f'/esign/{cid}/verify')
        self.assertEqual(self.ok(self.cpa, 'get', f'/cases/{cid}')['status'], 'verified')
        d = self.ok(self.cpa, 'post', f'/filing/{cid}/file', {'refund_status': 'refund', 'e_filed': True, 'copy_shared': True})
        self.assertEqual(d['status'], 'filed')
        d = self.ok(self.support, 'post', f'/filing/{cid}/inform')
        self.assertEqual(Case.objects.get(case_id=cid).status, CaseStatus.CLOSED)


PDF = b'%PDF-1.7\n1 0 obj << >> endobj\n%%EOF'


@__import__('django.test', fromlist=['override_settings']).override_settings(PRIVATE_FILES_DIR=__import__('pathlib').Path(__import__('tempfile').mkdtemp(prefix='tx-journey-')))
class ClientPortalJourneyTests(APITestCase):
    """The same journey seen from the client's portal at each step: their case, the document upload, the invoice, signing, the filed return
    and its PDF, a help request answered by Support, and where their referral rewards go."""

    setUp, api, ok = WholeJourneyTests.setUp, WholeJourneyTests.api, WholeJourneyTests.ok

    def portal(self, method, path, body=None, fmt='json'):
        tok = issue_token(self.kavita, aal='aal1', amr=['email_otp'])[0]
        r = getattr(self.client, method)('/api/portal' + path, body or {}, format=fmt, HTTP_AUTHORIZATION='Bearer ' + tok)
        self.assertLess(r.status_code, 300, f'client {method} {path} -> {r.status_code} {r.content[:300]}')
        return r

    def mine(self):
        return self.portal('get', '/case').json()['cases'][0]

    def test_a_client_follows_their_return_in_the_portal(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from leads.models import Lead
        from securedata.models import ProtectedDetails
        from audit.models import AuditEntry
        self.kavita = Profile.objects.create(email='kavita@example.com', role=Role.CLIENT, full_name='Kavita Sharma', status='active')
        lead = self.ok(self.owner, 'post', '/leads', {'name': 'Kavita Sharma', 'phone': '4155550143', 'email': 'kavita@example.com', 'visa': 'H1B', 'state': 'Texas', 'source': 'MT', 'owner': self.agent.pk})
        lead_id = lead.get('lead_id') or lead['id']
        ProtectedDetails.objects.create(lead=Lead.objects.get(lead_id=lead_id), ssn_last4='4321')
        cid = self.ok(self.agent, 'post', f'/cases/from-lead/{lead_id}', {'return_type': 'Federal + State'})['id']
        self.assertEqual(self.mine()['id'], cid)

        # the client sends a document from the portal; the case moves on
        self.portal('post', f'/cases/{cid}/documents', {'name': 'W-2', 'note': '', 'files': [SimpleUploadedFile('w2.pdf', PDF, content_type='application/pdf')]}, fmt='multipart')
        self.ok(self.agent, 'post', f'/cases/{cid}/external-docs')
        self.ok(self.process, 'post', f'/cases/{cid}/docs/approve-all')
        self.ok(self.process, 'post', f'/cases/{cid}/approve', {'cpa': self.cpa.pk, 'file_no': 'TP-7002'})
        self.ok(self.cpa, 'post', f'/cases/{cid}/quote', {'lines': [{'svc': 'Federal 1040', 'amt': 220}], 'note': ''})

        # Billing logs the client's answer, invoices; the client sees the invoice and it is paid
        from django.utils import timezone
        from datetime import timedelta
        self.ok(self.billing, 'post', f'/cases/{cid}/billing-note', {'response': True, 'disposition': 'willpay', 'note': 'Pays Friday', 'next_at': (timezone.now() + timedelta(days=2)).isoformat()})
        d = self.ok(self.billing, 'post', f'/cases/{cid}/invoice', {'discount': 0, 'channel': 'Email + portal'})
        inv = self.mine()['invoice']
        self.assertEqual((inv['total'], inv['settled']), (220.0, False))
        self.ok(self.billing, 'post', f'/cases/{cid}/payments', {'amount': d['invoice']['fee'], 'method': 'Zelle'})
        self.assertTrue(self.mine()['invoice']['settled'])
        self.ok(self.billing, 'post', f'/cases/{cid}/confirm-payment', {'cpa': self.cpa.pk})

        # signing: the client is asked to sign
        self.ok(self.cpa, 'post', f'/esign/{cid}/start', {'summary': 'Federal refund', 'instructions': 'Sign Form 8879'})
        self.assertTrue(self.mine()['sign']['waiting'])
        self.ok(self.support, 'post', f'/esign/{cid}/signed', {'name': 'Kavita Sharma', 'via': 'Email'})
        self.ok(self.support, 'post', f'/esign/{cid}/verify')

        # filed: the summary appears, the CPA adds the PDF, the client downloads it (audited)
        self.ok(self.cpa, 'post', f'/filing/{cid}/file', {'refund_status': 'refund', 'e_filed': True, 'copy_shared': True})
        f = self.mine()['filed']
        self.assertEqual((f['taxpayer'], f['ssn_last4'], f['file_no'], f['copy']['available']), ('Kavita Sharma', '4321', 'TP-7002', False))
        up = self.client.post(f'/api/cases/{cid}/return-copy', {'file': SimpleUploadedFile('return.pdf', PDF, content_type='application/pdf')}, format='multipart',
                              HTTP_AUTHORIZATION='Bearer ' + issue_token(self.cpa)[0])
        self.assertEqual(up.status_code, 201, up.content)
        self.assertTrue(self.mine()['filed']['copy']['available'])
        self.assertEqual(self.portal('get', f'/cases/{cid}/return-copy').content, PDF)
        self.assertTrue(AuditEntry.objects.filter(action='portal.return.download').exists())
        self.ok(self.support, 'post', f'/filing/{cid}/inform')
        self.assertEqual(self.mine()['status'], 'closed')

        # a help request: Support resolves it and the client sees the answer
        self.portal('post', '/tickets', {'category': 'Refund status', 'message': 'When will my refund arrive?'})
        tid = self.portal('get', '/tickets').json()['tickets'][0]['id']
        self.ok(self.support, 'post', f'/tickets/{tid}/resolve', {'channel': 'Email', 'note': 'The IRS says 3 weeks; we sent you the link.'})
        t = self.portal('get', '/tickets').json()['tickets'][0]
        self.assertEqual((t['status'], t['resolution']['note']), ('resolved', 'The IRS says 3 weeks; we sent you the link.'))

        # referrals: the client sets where rewards go
        self.portal('put', '/referrals/payout', {'method': 'Zelle', 'detail': 'kavita@example.com'})
        self.assertEqual(self.portal('get', '/referrals').json()['payout']['method'], 'Zelle')
