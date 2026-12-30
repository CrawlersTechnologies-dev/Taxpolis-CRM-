from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status as http
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts import phones
from accounts.models import Profile, Role
from accounts.roleperms import has
from audit import core as audit
from leads.models import Lead
from securedata.scan import sensitive_kind

from . import caserules, filetypes, listing, services
from .models import BILL_DISPOSITIONS, Case, CaseEvent, CaseStatus, DocField
from .permissions import can_act_on_case, can_edit_file_info, can_fix_file_numbers, visible_cases_queryset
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


def with_related(qs):
    """Load everything the case list needs in a handful of queries, instead of a set of queries for every case."""
    return qs.select_related('lead', 'lead__protected', 'lead__referral', 'agent', 'review_cpa', 'exec_cpa', 'filing_record', 'filing_record__filed_by',
                             'quote', 'quote__by', 'invoice', 'signature', 'questionnaire').prefetch_related(
        'estimates__by', 'estimate_sends__by', 'estimate_files__uploaded_by', 'docs', 'docs__stored_files', 'reviews__by', 'history__by', 'filing_record__informed', 'invoice__payments', 'signature__contacts__by')


class CaseListView(APIView):
    """List all cases visible to this user with optional filtering and search."""

    def get(self, request):
        qs = visible_cases_queryset(request.user, with_related(Case.objects.all()))
        everything = qs  # what this person may see, before search or any narrowing: the counts are about this

        q = request.query_params.get('q', '').strip()
        if q:
            qs = qs.filter(
                Q(case_id__icontains=q) |
                Q(file_no__icontains=q) |
                Q(lead__lead_id__icontains=q) |
                Q(lead__name__icontains=q) |
                Q(lead__email__icontains=q) |
                Q(lead__alt_email__icontains=q) |
                phone_match(q) |
                filetypes.search_q(q, phones.can_see_full())
            )

        params = request.query_params
        if params.get('filter') == 'returned':  # the older name for two stages together
            qs = qs.filter(status__in=[CaseStatus.RETURNED, CaseStatus.RESUBMISSION])
        qs = listing.apply(qs, params, request.user)
        if params.get('lead_ids') == '1':  # Message all: every client in this list, not only the page shown
            from messaging.bulk import MAX_AT_ONCE, can_message_all
            if not can_message_all(request.user):
                raise PermissionDenied('Only team leads and the Owner can message many clients at once.')
            ids = list(dict.fromkeys(qs.values_list('lead__lead_id', flat=True)))
            return Response({'lead_ids': ids[:MAX_AT_ONCE], 'total': len(ids), 'max': MAX_AT_ONCE})
        rows, info = listing.page_of(qs, params)
        out = {'results': CaseDetailSerializer(rows, many=True).data, **info}
        if params.get('counts') == '1':
            from messaging.bulk import can_message_all
            out['can_message_all'] = can_message_all(request.user)
            excluded = [s for s in (params.get('exclude') or '').split(',') if s]
            out['by_status'], out['chips'] = listing.counts(everything, request.user, excluded, filed=params.get('filed_counts') == '1')
            if params.get('type_counts') == '1':
                out['file_type_counts'] = listing.file_type_counts(everything, excluded)
        return Response(out)


class ReviewStatsView(APIView):
    """Process's return rate: how many of all reviews sent the file back. A single number, so the screen does not need every case."""

    def get(self, request):
        if request.user.role not in (Role.PROCESS, Role.OWNER):
            raise PermissionDenied('Only Process can open this.')
        from .models import CaseReview
        total = CaseReview.objects.count()
        returned = CaseReview.objects.filter(result='returned').count()
        return Response({'reviews': total, 'returned': returned, 'return_rate': round(returned / total * 100) if total else 0})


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
            'file_types': filetypes.all_types(),
            'doc_fields': [{'name': f.name, 'auto': f.auto, 'tags': f.tags, 'required': f.required} for f in DocField.objects.filter(active=True, kind='file')],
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
        try:
            services.external_documents_received(case, request.user)
        except ValueError as err:
            return Response({'detail': str(err)}, status=http.HTTP_400_BAD_REQUEST)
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
            types = filetypes.clean_types(request.data['file_types'], request.user) if 'file_types' in request.data else None
            olds = filetypes.clean_old_nos(request.data['old_files'], (file_no or case.file_no or '').upper()) if 'old_files' in request.data else None
            services.approve_case(case, cpa, request.user, file_no=file_no)
        except ValueError as err:
            return Response({'detail': str(err)}, status=http.HTTP_400_BAD_REQUEST)
        if types is not None:
            case.file_types = types
            case.save(update_fields=['file_types'])
        if olds is not None:
            filetypes.set_old_nos(case, olds)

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
        try:
            services.client_submit(case, by_client=False)  # the staff-side shortcut; the client's own Submit goes through doclinks
        except ValueError as err:
            return Response({'detail': str(err)}, status=http.HTTP_400_BAD_REQUEST)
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
            quote = services.submit_quotation(case, lines, note, request.user, request.data.get('fee_min'), request.data.get('fee_max'), request.data.get('last_fee'))
        except ValueError as err:
            return Response({'detail': str(err)}, status=http.HTTP_400_BAD_REQUEST)

        audit.record(request, 'case.quote', f'Submitted quotation (${quote.total_amount:,.2f})', case.case_id)
        return Response(CaseDetailSerializer(get_case(request, case_id)).data)


class CaseEstimateView(APIView):
    """The CPA's tax planning estimate: the first one goes to Billing (the case moves on); later ones are revisions kept as new versions."""

    def post(self, request, case_id):
        from . import estimates
        case = get_case(request, case_id)
        if not (estimates.can_prepare(request.user, case) or estimates.can_revise(request.user, case)):
            raise PermissionDenied('You can’t prepare or revise this estimate now.')
        try:
            est = estimates.save_estimate(case, request.user, request.data)
        except ValueError as err:
            return Response({'detail': str(err)}, status=http.HTTP_400_BAD_REQUEST)
        audit.record(request, 'case.estimate', f'Saved estimate v{est.version} (fee ${est.fee:,.2f})', case.case_id)
        return Response(CaseDetailSerializer(get_case(request, case_id)).data)


ASSIGN_DUES, ASSIGN_BANK = 'Pending dues', 'Collect bank details'


class CaseAssignSupportView(APIView):
    """The CPA asks Support to help a client who hasn't paid (kind=dues) or hasn't given refund bank details (kind=bank). It becomes a ticket for Support."""

    def post(self, request, case_id):
        from tickets import services as ticket_services
        if request.user.role not in ('cpa', 'owner'):
            raise PermissionDenied('Only the CPA and the Owner can assign a client to Support.')
        case = get_case(request, case_id)
        kind = request.data.get('kind')
        if kind not in ('dues', 'bank'):
            raise ValidationError('Choose dues or bank details.')
        note = str(request.data.get('note') or '').strip()
        subject = f'{ASSIGN_DUES if kind == "dues" else ASSIGN_BANK} · {case.lead.name}'
        body = f'Assigned by {request.user.full_name} (CPA) · {case.file_no or case.case_id}: ' + (note or ('Client has not paid yet. Please call and resend the payment link.' if kind == 'dues' else 'Please collect the refund bank details so we can file.'))
        ticket = ticket_services.create(request, request.user, case.lead, subject, body, 'Portal', 'Billing' if kind == 'dues' else 'Other', 'High')
        CaseEvent.objects.create(case=case, kind='case', by=request.user, at=timezone.now(), text=f'Assigned to Support · ticket {ticket.ticket_id}')
        from work.notify import tell
        tell(f'{case.lead.name} assigned to Support by {request.user.full_name} · {ticket.ticket_id}', case.lead, roles=[Role.SUPPORT], skip=request.user)
        return Response({'ticket_id': ticket.ticket_id}, status=http.HTTP_201_CREATED)


class CpaFlagsView(APIView):
    """For the CPA's My leads and Billing's lists: per open file, is the refund bank missing, did the client ask for a paper cheque, and is Support already on it?"""

    def get(self, request):
        from tickets.models import Ticket
        if request.user.role not in ('cpa', 'owner', 'billing'):
            raise PermissionDenied('Only the CPA, Billing and the Owner can open this.')
        cases = list(visible_cases_queryset(request.user, Case.objects.exclude(status=CaseStatus.CLOSED).select_related('lead', 'lead__protected')))
        tickets = {}
        for t in Ticket.objects.filter(status=Ticket.Status.OPEN, source=Ticket.Source.CPA, lead__in=[c.lead for c in cases]).filter(Q(subject__startswith=ASSIGN_DUES) | Q(subject__startswith=ASSIGN_BANK)).order_by('id'):
            tickets[t.lead_id] = t.ticket_id
        out = {}
        for c in cases:
            d = getattr(c.lead, 'protected', None)
            cheque = bool(d and d.refund_by_cheque)
            out[c.case_id] = {'bank_missing': not (d and (d.bank_last4 or d.refund_by_cheque)), 'cheque': cheque, 'support_ticket': tickets.get(c.lead_id)}
        return Response(out)


class CaseEstimateSendView(APIView):
    """Billing sends the estimate to the client by WhatsApp, email or text."""

    def post(self, request, case_id):
        from . import estimates
        case = get_case(request, case_id)
        if not estimates.can_send(request.user, case):
            raise PermissionDenied('You can’t send this estimate to the client.')
        try:
            estimates.send_to_client(request, case, request.user, request.data.get('channel'), request.data.get('subject'), request.data.get('body'),
                                     attach_files=request.data.get('attach_files') is True)
        except ValueError as err:
            return Response({'detail': str(err)}, status=http.HTTP_400_BAD_REQUEST)
        return Response(CaseDetailSerializer(get_case(request, case_id)).data)


class CaseFileInfoView(APIView):
    """File type and old file numbers of one case. GET gives the choices, the file history and the possible earlier files
    (returning client); POST changes them (Owner, Process, or the CPA on the file). A mistyped current file number is corrected with `file_no`."""

    def get(self, request, case_id):
        case = get_case(request, case_id)
        can = can_edit_file_info(request.user, case)
        can_numbers = can_fix_file_numbers(request.user, case)
        return Response({
            'can_edit': can, 'can_edit_numbers': can_numbers, 'types': filetypes.all_types(), 'file_types': case.file_types, 'old_file_nos': filetypes.old_list(case),
            'history': filetypes.history(case), 'file_no': case.file_no, 'tax_year': case.tax_year,
            'previous': filetypes.previous_file(case), 'return_kind': case.return_kind, 'extension_filed': case.extension_filed,
            'return_kinds': caserules.return_kinds(),
            'possible': filetypes.matches(case) if can else [],
        })

    def post(self, request, case_id):
        case = get_case(request, case_id)
        data = request.data
        numbers = 'file_no' in data or 'old_files' in data
        if not (can_fix_file_numbers if numbers and 'file_types' not in data and 'return_kind' not in data and 'extension_filed' not in data else can_edit_file_info)(request.user, case):
            raise PermissionDenied('Only the Owner, Process or the CPA on this file can change the file type or file numbers.')
        try:
            if 'file_no' in data:
                old_no = case.file_no
                new_no = services.correct_file_no(case, data['file_no'])
                if new_no != old_no:
                    CaseEvent.objects.create(case=case, kind='edit', text=f'File number corrected from {old_no or "none"} to {new_no} by {request.user.full_name}', by=request.user, at=timezone.now())
                    audit.record(request, 'case.file_no', f'Corrected the file number: {old_no or "none"} to {new_no}', case.case_id)
            if 'file_types' in data:
                case.file_types = filetypes.clean_types(data['file_types'], request.user)
                case.save(update_fields=['file_types'])
                audit.record(request, 'case.file_type', 'Set file type: ' + (', '.join(case.file_types) or 'none'), case.case_id)
            if 'return_kind' in data or 'extension_filed' in data:
                if 'return_kind' in data:
                    kinds = {k['code']: k['label'] for k in caserules.return_kinds()}
                    if data['return_kind'] not in kinds:
                        raise ValueError('Pick one of the return kinds in the list.')
                    case.return_kind = data['return_kind']
                if 'extension_filed' in data:
                    case.extension_filed = bool(data['extension_filed'])
                case.save(update_fields=['return_kind', 'extension_filed'])
                label = {k['code']: k['label'] for k in caserules.return_kinds()}.get(case.return_kind, case.return_kind)
                audit.record(request, 'case.return_kind', f"Set return: {label}{', extension filed' if case.extension_filed else ''}", case.case_id)
            if 'old_files' in data:
                filetypes.set_old_nos(case, filetypes.clean_old_nos(data['old_files'], case.file_no))
                audit.record(request, 'case.old_files', 'Set old file numbers: ' + (case.old_file_nos or 'none'), case.case_id)
        except ValueError as err:
            return Response({'detail': str(err)}, status=http.HTTP_400_BAD_REQUEST)
        return self.get(request, case_id)


class CaseSendToProcessView(APIView):
    """The agent checked the documents the client sent from the link and moves the file to Process."""

    def post(self, request, case_id):
        case = get_case(request, case_id)
        if not can_act_on_case(request.user, case):
            raise PermissionDenied('Only the agent on this file can send it to Process.')
        try:
            services.agent_send_to_process(case, request.user)
        except ValueError as err:
            return Response({'detail': str(err)}, status=http.HTTP_400_BAD_REQUEST)
        audit.record(request, 'case.agent_to_process', 'Agent reviewed the link documents and sent them to Process', case.case_id)
        return Response(CaseDetailSerializer(get_case(request, case_id)).data)


class CaseReopenView(APIView):
    """The agent lets the client send the documents again (nothing goes to Process)."""

    def post(self, request, case_id):
        case = get_case(request, case_id)
        if not can_act_on_case(request.user, case):
            raise PermissionDenied('Only the agent on this file can do this.')
        try:
            services.reopen_for_client(case, request.user, str(request.data.get('note') or '').strip()[:300])
        except ValueError as err:
            return Response({'detail': str(err)}, status=http.HTTP_400_BAD_REQUEST)
        audit.record(request, 'case.reopen_upload', 'Agent asked the client to send documents again', case.case_id)
        return Response(CaseDetailSerializer(get_case(request, case_id)).data)


class CaseTakeView(APIView):
    """A CPA takes a file that is waiting for a quote but has no CPA (the CPA it was given to no longer exists). The first CPA to press it gets it."""

    def post(self, request, case_id):
        u = request.user
        if u.role != Role.CPA:
            raise PermissionDenied('Only a CPA can take a file.')
        case = get_case(request, case_id)
        won = Case.objects.filter(pk=case.pk, status=CaseStatus.CPA_REVIEW, review_cpa__isnull=True).update(review_cpa=u)
        if not won:
            raise ValidationError('This file already has a CPA.')
        CaseEvent.objects.create(case=case, kind='work', text=f'{u.full_name} took this file (it had no CPA)', by=u, at=timezone.now())
        audit.record(request, 'case.cpa_take', 'Took an unassigned file', f'{case.case_id} · {case.lead.name}')
        return Response(CaseDetailSerializer(get_case(request, case_id)).data)


class CaseBillingNoteView(APIView):
    """Billing records what the client said (disposition) and adds remarks on a file that has an estimate. Billing and the Owner only."""

    def post(self, request, case_id):
        u = request.user
        if u.role not in (Role.BILLING, Role.OWNER):
            raise PermissionDenied('Only Billing can update this.')
        case = get_case(request, case_id)
        d = request.data
        if d.get('response'):
            return self.log_response(request, case, d)
        did = []
        if 'disposition' in d:
            v = (d.get('disposition') or '').strip()
            if v and v not in BILL_DISPOSITIONS:
                raise ValidationError('Choose one of the listed outcomes.')
            case.bill_disposition = v
            did.append('outcome: ' + (BILL_DISPOSITIONS.get(v) or 'cleared'))
        remark = (d.get('remark') or '').strip()
        if 'remark' in d:
            if not remark:
                raise ValidationError('Write the remark first.')
            if len(remark) > 300:
                raise ValidationError('Keep the remark under 300 characters.')
            case.bill_remarks = (list(case.bill_remarks or []) + [{'by': u.full_name, 'text': remark, 'at': int(timezone.now().timestamp() * 1000)}])[-50:]
            did.append('remark')
        if not did:
            raise ValidationError('Nothing to save.')
        case.save(update_fields=['bill_disposition', 'bill_remarks', 'updated_at'])
        audit.record(request, 'case.billing_note', 'Billing updated a file: ' + ', '.join(did), f'{case.case_id} · {case.lead.name}')
        return Response(CaseDetailSerializer(get_case(request, case_id)).data)

    @transaction.atomic
    def log_response(self, request, case, d):
        """Log response (as in the prototype): what the client said, a note and when to follow up. "Will pay on date" needs the date.
        Sets the file's disposition, keeps the response on the file, writes the case history and gives Billing a follow-up task."""
        from django.utils.dateparse import parse_datetime
        from work.models import Task
        u = request.user
        if case.status not in (CaseStatus.BILLING, CaseStatus.INVOICED, CaseStatus.PAID):
            raise ValidationError('Responses are logged while the file is with Billing, invoiced or paid.')
        st = (d.get('disposition') or '').strip()
        if st not in BILL_DISPOSITIONS:
            raise ValidationError('Choose the client’s response.')
        note = str(d.get('note') or '').strip()
        if len(note) > 300:
            raise ValidationError('Keep the note under 300 characters.')
        if sensitive_kind(note):
            raise ValidationError('The note seems to contain an SSN or account number. Remove it.')
        raw = str(d.get('next_at') or '').strip()
        nxt = parse_datetime(raw) if raw else None
        if raw and (not nxt or timezone.is_naive(nxt)):
            raise ValidationError('Pick a valid follow-up date and time.')
        if st == 'willpay' and not nxt:
            raise ValidationError('Pick the date they said they will pay.')
        now = timezone.now()
        if nxt and nxt < now - timedelta(minutes=5):
            raise ValidationError('The follow-up date is in the past.')
        label = BILL_DISPOSITIONS[st]
        case.bill_disposition = st
        case.bill_next_at = nxt
        case.bill_log = ([{'st': st, 'label': label, 'note': note, 'next': nxt.isoformat() if nxt else None, 'by': u.full_name, 'at': now.isoformat()}] + list(case.bill_log or []))[:50]
        if note:
            case.bill_remarks = (list(case.bill_remarks or []) + [{'by': u.full_name, 'text': note, 'at': int(now.timestamp() * 1000)}])[-50:]
        case.save(update_fields=['bill_disposition', 'bill_next_at', 'bill_log', 'bill_remarks', 'updated_at'])
        when = timezone.localtime(nxt).strftime('%b %d, %I:%M %p') if nxt else ''
        CaseEvent.objects.create(case=case, kind='payment', by=u, at=now,
                                 text=f'Billing response: {label}' + (f' · {note}' if note else '') + (f' · follow up {when}' if nxt else ''))
        if nxt:
            Task.objects.create(title=f'Follow up {case.lead.name}: {label}'[:200], assignee=u, role=Role.BILLING, lead=case.lead, due_at=nxt)
        audit.record(request, 'case.billing_response', f'Billing logged a response: {label}', f'{case.case_id} · {case.lead.name}')
        return Response(CaseDetailSerializer(get_case(request, case.case_id)).data)


class CaseCpaBackView(APIView):
    """The CPA sends the file back to Process with remarks (the Roles switch 'CPA: send a file back to Process')."""

    def post(self, request, case_id):
        case = get_case(request, case_id)
        u = request.user
        if not (u.role == Role.OWNER or (u.role == Role.CPA and case.review_cpa_id == u.pk and has(u, 'case.cpaBack'))):
            raise PermissionDenied('Only the CPA on this file can send it back to Process.')
        d = request.data
        try:
            services.cpa_send_back(case, u, d.get('why'), d.get('remarks'), d.get('docs'), d.get('other'), d.get('want'))
        except ValueError as err:
            return Response({'detail': str(err)}, status=http.HTTP_400_BAD_REQUEST)
        audit.record(request, 'case.cpa_back', f"Sent back to Process: {d.get('why')}", case.case_id)
        return Response(CaseDetailSerializer(get_case(request, case_id)).data)
