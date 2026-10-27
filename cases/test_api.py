import uuid
from django.test import TestCase
from rest_framework.test import APIClient

from accounts.models import Profile, Role
from accounts.tests import sign_in
from leads.models import Lead, LeadSource
from cases.models import Case, CaseDocument, CaseStatus, DocStatus
from cases import services


class CaseApiTestCase(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.owner = self.person(Role.OWNER, 'Owner Upaad')
        self.anita = self.person(Role.CALLER, 'Anita K.')
        self.rahul = self.person(Role.CALLER, 'Rahul M.')
        self.process = self.person(Role.PROCESS, 'Nandini P.')
        self.cpa = self.person(Role.CPA, 'Meera Rao')
        self.compliance = self.person(Role.COMPLIANCE, 'Sunil R.')

        self.mt = LeadSource.objects.get(prefix='MT')
        self.lead_a = Lead.objects.create(
            name='Aarav Mehta', phone='2145550101', email='aarav@x.com',
            source=self.mt, owner=self.anita, created_by=self.owner
        )
        self.lead_r = Lead.objects.create(
            name='Rohit Sharma', phone='2145550102', email='rohit@x.com',
            source=self.mt, owner=self.rahul, created_by=self.owner
        )

        self.case_a, _ = services.get_or_create_case(self.lead_a, self.anita)
        self.case_r, _ = services.get_or_create_case(self.lead_r, self.rahul)

    def person(self, role, name):
        return Profile.objects.create(email=f'{uuid.uuid4().hex[:8]}@t.local', full_name=name, role=role)

    def as_(self, profile, aal='aal2'):
        sign_in(self.client, profile, aal=aal)
        return self.client

    def test_case_list_permissions(self):
        # Anita sees only her own case
        r = self.as_(self.anita).get('/api/cases')
        self.assertEqual(r.status_code, 200)
        ids = [c['id'] for c in r.json()['results']]
        self.assertIn(self.case_a.case_id, ids)
        self.assertNotIn(self.case_r.case_id, ids)

        # Owner and Process see all cases
        r_owner = self.as_(self.owner).get('/api/cases')
        self.assertEqual(r_owner.status_code, 200)
        self.assertEqual(len(r_owner.json()['results']), 2)

        r_proc = self.as_(self.process).get('/api/cases')
        self.assertEqual(r_proc.status_code, 200)
        self.assertEqual(len(r_proc.json()['results']), 2)

    def test_case_detail(self):
        r = self.as_(self.anita).get(f'/api/cases/{self.case_a.case_id}')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['clientName'], 'Aarav Mehta')
        self.assertEqual(r.json()['status'], 'link_shared')
        self.assertGreater(len(r.json()['docs']), 0)

        # Anita cannot view Rahul's case
        r_forbidden = self.as_(self.anita).get(f'/api/cases/{self.case_r.case_id}')
        self.assertEqual(r_forbidden.status_code, 404)

    def test_create_case_from_lead(self):
        lead_new = Lead.objects.create(
            name='Divya Nair', phone='2145550103', email='divya@x.com',
            source=self.mt, owner=self.anita, created_by=self.owner
        )
        r = self.as_(self.anita).post(f'/api/cases/from-lead/{lead_new.lead_id}', {'return_type': 'Federal + State'})
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.json()['clientName'], 'Divya Nair')
        self.assertTrue(r.json()['id'].startswith('TX-'))

    def test_external_docs_received_and_process_review(self):
        # 1. Anita marks external docs received
        r = self.as_(self.anita).post(f'/api/cases/{self.case_a.case_id}/external-docs')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['status'], 'submitted')

        # 2. Process flags W-2
        doc = self.case_a.docs.get(name='W-2')
        r_flag = self.as_(self.process).post(
            f'/api/cases/{self.case_a.case_id}/docs/{doc.id}/review',
            {'ok': False, 'remark': 'Blurry scan'},
            format='json'
        )
        self.assertEqual(r_flag.status_code, 200)

        # 3. Process returns case to Anita
        r_ret = self.as_(self.process).post(
            f'/api/cases/{self.case_a.case_id}/return',
            {'remarks': 'Please ask Aarav for a clearer W-2 scan'},
            format='json'
        )
        self.assertEqual(r_ret.status_code, 200)
        self.assertEqual(r_ret.json()['status'], 'returned')

        # 4. Anita requests resubmission
        r_resub = self.as_(self.anita).post(
            f'/api/cases/{self.case_a.case_id}/resubmit',
            {'note': 'Called client to re-upload W-2', 'channel': 'Phone call'}
        )
        self.assertEqual(r_resub.status_code, 200)
        self.assertEqual(r_resub.json()['status'], 'resubmission')
        self.assertEqual(r_resub.json()['round'], 2)

        # 5. Client submits documents for round 2
        r_sub = self.as_(self.anita).post(f'/api/cases/{self.case_a.case_id}/submit')
        self.assertEqual(r_sub.status_code, 200)
        self.assertEqual(r_sub.json()['status'], 'submitted')

        # 6. Process approves all docs and approves case for CPA
        self.as_(self.process).post(
            f'/api/cases/{self.case_a.case_id}/docs/{doc.id}/review',
            {'ok': True}
        )
        self.as_(self.process).post(f'/api/cases/{self.case_a.case_id}/docs/approve-all')

        r_appr = self.as_(self.process).post(
            f'/api/cases/{self.case_a.case_id}/approve',
            {'cpa': self.cpa.id, 'file_no': 'TP-0042'}
        )
        self.assertEqual(r_appr.status_code, 200)
        self.assertEqual(r_appr.json()['status'], 'cpa_review')
        self.assertEqual(r_appr.json()['fileNo'], 'TP-0042')
        self.assertEqual(r_appr.json()['reviewCpa'], 'Meera Rao')

        # 7. CPA submits quotation
        lines = [
            {'svc': 'Federal 1040', 'amt': 220},
            {'svc': 'Texas state return', 'amt': 90},
        ]
        r_quote = self.as_(self.cpa).post(
            f'/api/cases/{self.case_a.case_id}/quote',
            {'lines': lines, 'note': 'H-1B first year'},
            format='json'
        )
        self.assertEqual(r_quote.status_code, 200)
        self.assertEqual(r_quote.json()['status'], 'billing')
        self.assertEqual(r_quote.json()['quote']['total'], 310.0)
        self.assertEqual(len(r_quote.json()['quote']['lines']), 2)
