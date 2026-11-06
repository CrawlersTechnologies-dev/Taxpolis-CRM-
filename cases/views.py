from django.db.models import Q
from django.shortcuts import get_object_or_404
from rest_framework import status as http
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts import phones
from accounts.models import Profile, Role
from audit import core as audit
from leads.models import Lead

from . import services
from .models import Case, CaseStatus, DocField
from .permissions import can_act_on_case, visible_cases_queryset
from .serializers import CaseDetailSerializer


def phone_match(q):
    """Case search by phone digits (main or alternate). Only people who may see full numbers can search this way:
    a hidden number can't be found by guessing digits."""
    if not phones.can_see_full():
        return Q(pk__in=[])
    digits = ''.join(c for c in q if c.isdigit())
    match = Q(lead__phone__icontains=q) | Q(lead__alt_phone__icontains=q)
    return match | Q(lead__alt_phone_key__contains=digits) if len(digits) >= 4 else match


def get_case(request, case_id):
    """Retrieve case visible to the requesting user."""
    base = visible_cases_queryset(
        request.user,
        Case.objects.select_related('lead', 'agent', 'review_cpa', 'exec_cpa', 'filing_record').prefetch_related('docs', 'reviews', 'history', 'filing_record__informed')
    )
    return get_object_or_404(base, case_id=case_id.upper())


class CaseListView(APIView):
    """List all cases visible to this user with optional filtering and search."""

    def get(self, request):
        qs = visible_cases_queryset(
            request.user,
            Case.objects.select_related('lead', 'agent', 'review_cpa', 'exec_cpa', 'filing_record').prefetch_related('docs', 'reviews', 'history', 'filing_record__informed')
        )

        q = request.query_params.get('q', '').strip()
        if q:
            qs = qs.filter(
                Q(case_id__icontains=q) |
                Q(file_no__icontains=q) |
                Q(lead__lead_id__icontains=q) |
                Q(lead__name__icontains=q) |
                Q(lead__email__icontains=q) |
                Q(lead__alt_email__icontains=q) |
                phone_match(q)
            )

        stage_filter = request.query_params.get('filter')
        if stage_filter == 'open':
            qs = qs.exclude(status=CaseStatus.CLOSED)
        elif stage_filter == 'process':
            qs = qs.filter(status=CaseStatus.SUBMITTED)
        elif stage_filter == 'returned':
            qs = qs.filter(status__in=[CaseStatus.RETURNED, CaseStatus.RESUBMISSION])

        data = CaseDetailSerializer(qs, many=True).data
        return Response({'results': data, 'total': len(data)})


class CaseDetailView(APIView):
    """Get single case details."""

    def get(self, request, case_id):
        case = get_case(request, case_id)
        audit.record(request, 'case.view', 'Viewed case details', f'{case.case_id} · {case.lead.name}')
        return Response(CaseDetailSerializer(case).data)


class CaseMetaView(APIView):
    """Metadata needed for case workflows (active CPAs, doc library)."""

    def get(self, request):
        cpas = Profile.objects.filter(role=Role.CPA).exclude(status=Profile.Status.DEACTIVATED)
        # the file number each CPA's firm would give the next file, so Process sees the right series when choosing a CPA
        return Response({
            'cpas': [{'id': c.id, 'name': c.full_name, 'next_file_no': services.next_file_no(services.firm_for(c))} for c in cpas],
            'doc_library': services.library_names(),
            'doc_fields': [{'name': f.name, 'auto': f.auto, 'tags': f.tags, 'required': f.required} for f in DocField.objects.filter(active=True)],
        })


class CaseFromLeadView(APIView):
    """Create or retrieve a case directly from a Lead."""

    def post(self, request, lead_id):
        lead = get_object_or_404(Lead, lead_id=lead_id.upper())
        ret = str(request.data.get('return_type') or 'Federal + State')[:60]
        docs = request.data.get('docs')
        if docs is not None and not (isinstance(docs, list) and docs and all(isinstance(d, str) for d in docs)):
            raise ValidationError('Pick at least one document.')
        case, created = services.get_or_create_case(lead, request.user, return_type=ret, docs=docs)
        audit.record(request, 'case.create', 'Created case from lead', f'{case.case_id} · {lead.name}')
        return Response(CaseDetailSerializer(case).data, status=http.HTTP_201_CREATED if created else http.HTTP_200_OK)


class CaseAddDocView(APIView):
    """Add a requested document to the case checklist."""

    def post(self, request, case_id):
        case = get_case(request, case_id)
        name = request.data.get('name', '').strip()
        if not name:
            raise ValidationError({'name': 'Document name is required.'})
        services.add_document_request(case, name, request.user)
        audit.record(request, 'case.doc_add', f'Requested document: {name}', case.case_id)
        return Response(CaseDetailSerializer(get_case(request, case_id)).data)


class CaseReviewDocView(APIView):
    """Process team reviews an individual document (approve or flag)."""

    def post(self, request, case_id, doc_id):
        case = get_case(request, case_id)
        if not can_act_on_case(request.user, case):
            raise PermissionDenied('Your role cannot review this case right now.')

        val = request.data.get('ok')
        ok = val is True or str(val).lower() in ('true', '1', 'yes')
        remark = request.data.get('remark', '')
        services.review_document(case, doc_id, ok, remark)
        return Response(CaseDetailSerializer(get_case(request, case_id)).data)


class CaseApproveAllDocsView(APIView):
    """Approve all uploaded documents in one click."""

    def post(self, request, case_id):
        case = get_case(request, case_id)
        if not can_act_on_case(request.user, case):
            raise PermissionDenied('Your role cannot review this case right now.')

        services.approve_all_uploaded(case)
        return Response(CaseDetailSerializer(get_case(request, case_id)).data)


class CaseExternalDocsView(APIView):
    """Confirm documents received via external sources (WhatsApp / email)."""

    def post(self, request, case_id):
        case = get_case(request, case_id)
        services.external_documents_received(case, request.user)
        audit.record(request, 'case.external_docs', 'Received external documents', case.case_id)
        return Response(CaseDetailSerializer(get_case(request, case_id)).data)


class CaseApproveView(APIView):
    """Process team approves all documents and assigns CPA."""

    def post(self, request, case_id):
        case = get_case(request, case_id)
        if not can_act_on_case(request.user, case):
            raise PermissionDenied('Your role cannot approve this case.')

        cpa_id = request.data.get('cpa')
        cpa = get_object_or_404(Profile, pk=cpa_id, role=Role.CPA)
        file_no = request.data.get('file_no')

        try:
            services.approve_case(case, cpa, request.user, file_no=file_no)
        except ValueError as err:
            return Response({'detail': str(err)}, status=http.HTTP_400_BAD_REQUEST)

        audit.record(request, 'case.approve', f'Approved and forwarded to CPA {cpa.full_name}', f'{case.case_id} · {case.file_no}')
        return Response(CaseDetailSerializer(get_case(request, case_id)).data)


class CaseReturnView(APIView):
    """Process team returns case to agent with remarks."""

    def post(self, request, case_id):
        case = get_case(request, case_id)
        if not can_act_on_case(request.user, case):
            raise PermissionDenied('Your role cannot return this case.')

        remarks = request.data.get('remarks', '').strip()
        try:
            services.return_case(case, remarks, request.user)
        except ValueError as err:
            return Response({'detail': str(err)}, status=http.HTTP_400_BAD_REQUEST)

        audit.record(request, 'case.return', f'Returned to agent: {remarks}', case.case_id)
        return Response(CaseDetailSerializer(get_case(request, case_id)).data)


class CaseResubmitView(APIView):
    """Agent contacted client; requests resubmission for next review round."""

    def post(self, request, case_id):
        case = get_case(request, case_id)
        if not can_act_on_case(request.user, case):
            raise PermissionDenied('Your role cannot request resubmission.')

        note = request.data.get('note', '').strip()
        channel = request.data.get('channel', 'Phone call')

        services.request_resubmission(case, note, channel, request.user)
        audit.record(request, 'case.resubmit', f'Requested resubmission via {channel}', case.case_id)
        return Response(CaseDetailSerializer(get_case(request, case_id)).data)


class CaseSubmitView(APIView):
    """Submit documents for process review (client portal or agent simulate submit)."""

    def post(self, request, case_id):
        case = get_case(request, case_id)
        services.client_submit(case)
        audit.record(request, 'case.submit', 'Documents submitted for review', case.case_id)
        return Response(CaseDetailSerializer(get_case(request, case_id)).data)


class CaseQuoteView(APIView):
    """CPA submits fee quotation, advancing case to Billing."""

    def post(self, request, case_id):
        case = get_case(request, case_id)
        if not can_act_on_case(request.user, case):
            raise PermissionDenied('Your role cannot quote this case.')

        lines = request.data.get('lines', [])
        note = request.data.get('note', '')

        try:
            quote = services.submit_quotation(case, lines, note, request.user)
        except ValueError as err:
            return Response({'detail': str(err)}, status=http.HTTP_400_BAD_REQUEST)

        audit.record(request, 'case.quote', f'Submitted quotation (${quote.total_amount:,.2f})', case.case_id)
        return Response(CaseDetailSerializer(get_case(request, case_id)).data)
