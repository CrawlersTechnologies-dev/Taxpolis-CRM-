from django.test import TestCase
from django.utils import timezone

from accounts.models import Profile, Role
from leads.models import Lead, LeadSource
from cases.models import Case, CaseDocument, CaseEvent, CaseQuote, CaseReview, CaseStatus, DocStatus
from cases import services
from work.models import Notification, Task


class CaseModelsTest(TestCase):
    def setUp(self):
        self.owner = Profile.objects.create(
            email='owner@taxpolis.test', full_name='Owner User', role=Role.OWNER
        )
        self.agent = Profile.objects.create(
            email='agent@taxpolis.test', full_name='Anita Agent', role=Role.CALLER
        )
        self.cpa = Profile.objects.create(
            email='cpa@taxpolis.test', full_name='Meera Rao', role=Role.CPA
        )
        self.process_user = Profile.objects.create(
            email='process@taxpolis.test', full_name='Nandini Process', role=Role.PROCESS
        )
        self.source = LeadSource.objects.filter(prefix='MT').first()
        if not self.source:
            self.source = LeadSource.objects.create(name='Meta Ads', prefix='MT', next_number=1000)
        self.lead = Lead.objects.create(
            lead_id='MT-1000',
            name='Rajesh Kumar',
            email='rajesh@example.com',
            phone='2145550199',
            source=self.source,
            owner=self.agent,
            created_by=self.owner,
        )

    def test_create_case(self):
        case_id = Case.allocate_case_id()
        self.assertEqual(case_id, 'TX-4101')

        case = Case.objects.create(
            case_id=case_id,
            lead=self.lead,
            agent=self.agent,
            ref_code='REF2101',
            status=CaseStatus.LINK_SHARED,
        )
        self.assertEqual(case.stage_owner, 'agent')
        self.assertEqual(case.step_number, 2)
        self.assertTrue(case.is_open)
        self.assertIsNone(case.file_no)

        # File number allocation
        file_no = Case.allocate_file_no()
        self.assertEqual(file_no, 'TP-0001')
        case.file_no = file_no
        case.save()

        # Next allocation increments
        next_file_no = Case.allocate_file_no()
        self.assertEqual(next_file_no, 'TP-0002')

    def test_case_documents_and_reviews(self):
        case = Case.objects.create(
            case_id=Case.allocate_case_id(),
            lead=self.lead,
            agent=self.agent,
            ref_code='REF2101',
        )

        doc1 = CaseDocument.objects.create(
            case=case, name='W-2', status=DocStatus.MISSING
        )
        doc2 = CaseDocument.objects.create(
            case=case, name='Passport / visa (I-797)', status=DocStatus.MISSING
        )
        self.assertEqual(case.docs.count(), 2)

        # Simulate upload
        doc1.status = DocStatus.UPLOADED
        doc1.file = 'w_2.pdf'
        doc1.version = 1
        doc1.uploaded_at = timezone.now()
        doc1.save()

        # Review record
        review = CaseReview.objects.create(
            case=case,
            round=1,
            by=self.owner,
            result='returned',
            remarks='W-2 blurry',
            rejected_docs=['W-2'],
        )
        self.assertEqual(case.reviews.count(), 1)
        self.assertEqual(case.reviews.first().remarks, 'W-2 blurry')

        # CaseEvent record
        event = CaseEvent.objects.create(
            case=case,
            kind='link',
            text='Document link shared with client',
            by=self.agent,
        )
        self.assertEqual(case.history.count(), 1)
        self.assertEqual(case.history.first().kind, 'link')

        # Quote record
        quote = CaseQuote.objects.create(
            case=case,
            by=self.cpa,
            lines=[{'svc': 'Federal 1040', 'amt': 220}, {'svc': 'State return', 'amt': 90}],
            note='Standard return',
            total_amount=310,
        )
        self.assertEqual(case.quote.total_amount, 310)
        self.assertEqual(len(case.quote.lines), 2)


class CaseServicesTest(TestCase):
    def setUp(self):
        self.owner = Profile.objects.create(
            email='owner2@taxpolis.test', full_name='Owner User', role=Role.OWNER
        )
        self.agent = Profile.objects.create(
            email='agent2@taxpolis.test', full_name='Anita Agent', role=Role.CALLER
        )
        self.cpa = Profile.objects.create(
            email='cpa2@taxpolis.test', full_name='Meera Rao', role=Role.CPA
        )
        self.process_user = Profile.objects.create(
            email='process2@taxpolis.test', full_name='Nandini Process', role=Role.PROCESS
        )
        self.source = LeadSource.objects.filter(prefix='MT').first()
        if not self.source:
            self.source = LeadSource.objects.create(name='Meta Ads', prefix='MT', next_number=1000)
        self.lead = Lead.objects.create(
            lead_id='MT-1002',
            name='Kavita Sharma',
            email='kavita@example.com',
            phone='2145550200',
            source=self.source,
            owner=self.agent,
            created_by=self.owner,
        )

    def test_full_process_review_workflow(self):
        # 1. Create case & checklist
        case, created = services.get_or_create_case(self.lead, self.agent, 'Federal + State + FBAR')
        self.assertTrue(created)
        self.assertEqual(case.status, CaseStatus.LINK_SHARED)
        self.assertTrue(case.docs.filter(name='India bank balances (FBAR)').exists())
        self.assertEqual(case.history.first().kind, 'link')

        # 2. Mark external documents received
        services.external_documents_received(case, self.agent)
        case.refresh_from_db()
        self.assertEqual(case.status, CaseStatus.SUBMITTED)
        self.assertTrue(Task.objects.filter(lead=self.lead, role=Role.PROCESS).exists())

        # 3. Process review: flag one document and return case to agent
        doc_w2 = case.docs.get(name='W-2')
        services.review_document(case, doc_w2.id, ok=False, remark='Image cropped')
        case = services.return_case(case, 'Please get full W-2 scan', self.process_user)
        self.assertEqual(case.status, CaseStatus.RETURNED)
        self.assertEqual(case.reviews.count(), 1)
        self.assertEqual(case.reviews.first().result, 'returned')

        # Verify task created for agent
        agent_task = Task.objects.filter(lead=self.lead, assignee=self.agent, done=False).first()
        self.assertIsNotNone(agent_task)
        self.assertIn('Correct documents', agent_task.title)

        # 4. Agent contacts client and requests resubmission
        case = services.request_resubmission(case, 'Called client on phone', 'Phone call', self.agent)
        self.assertEqual(case.status, CaseStatus.RESUBMISSION)
        self.assertEqual(case.round, 2)
        # Agent task should be completed
        agent_task.refresh_from_db()
        self.assertTrue(agent_task.done)

        # 5. Client re-uploads and submits
        services.review_document(case, doc_w2.id, ok=True)
        services.approve_all_uploaded(case)
        # Ensure remaining docs are approved
        case.docs.filter(status=DocStatus.MISSING).update(status=DocStatus.APPROVED)

        # 6. Process team approves case and assigns CPA
        case = services.approve_case(case, self.cpa, self.process_user)
        self.assertEqual(case.status, CaseStatus.CPA_REVIEW)
        self.assertEqual(case.file_no, 'TP-0001')
        self.assertEqual(case.review_cpa, self.cpa)

        # CPA task and notification
        cpa_task = Task.objects.filter(lead=self.lead, assignee=self.cpa, done=False).first()
        self.assertIsNotNone(cpa_task)
        self.assertIn('Prepare quotation', cpa_task.title)
        cpa_notif = Notification.objects.filter(lead=self.lead, recipient=self.cpa).first()
        self.assertIsNotNone(cpa_notif)

        # 7. CPA submits quotation
        lines = [
            {'svc': 'Federal 1040', 'amt': 220},
            {'svc': 'Texas state return', 'amt': 90},
            {'svc': 'FBAR (FinCEN 114)', 'amt': 120},
        ]
        quote = services.submit_quotation(case, lines, 'Standard H-1B return', self.cpa)
        case.refresh_from_db()
        self.assertEqual(case.status, CaseStatus.BILLING)
        self.assertEqual(quote.total_amount, 430)
        self.assertEqual(len(quote.lines), 3)

        # CPA task is completed
        cpa_task.refresh_from_db()
        self.assertTrue(cpa_task.done)

        # Billing task is created
        billing_task = Task.objects.filter(lead=self.lead, role=Role.BILLING, done=False).first()
        self.assertIsNotNone(billing_task)
        self.assertIn('Review invoice', billing_task.title)
