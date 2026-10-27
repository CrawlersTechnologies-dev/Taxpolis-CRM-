from django.test import TestCase
from django.utils import timezone

from accounts.models import Profile, Role
from leads.models import Lead, LeadSource
from cases.models import Case, CaseDocument, CaseEvent, CaseReview, CaseStatus, DocStatus


class CaseModelsTest(TestCase):
    def setUp(self):
        self.owner = Profile.objects.create(
            email='owner@taxpolis.test', full_name='Owner User', role=Role.OWNER
        )
        self.agent = Profile.objects.create(
            email='agent@taxpolis.test', full_name='Anita Agent', role=Role.CALLER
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
