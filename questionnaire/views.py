from django.shortcuts import get_object_or_404
from rest_framework import status as http
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Role
from audit import core as audit
from cases.models import Case
from cases.views import get_case
from doclinks.views import PublicView, services as link_services

from . import services
from .models import Questionnaire

READ_ROLES = (Role.OWNER, Role.PROCESS, Role.CPA, Role.CALLER, Role.SUPPORT, Role.BILLING)
FILL_ROLES = (Role.BILLING, Role.SUPPORT)  # the agent takes the details first; Billing, then Support, take what is still missing
REVEAL_ROLES = (Role.OWNER, Role.PROCESS, Role.CPA)  # who may see the full SSN / ITIN numbers


class UploadQuestionnaireView(PublicView):
    """The client fills in (and re-opens) their questionnaire from the secret upload link."""

    throttle_scope = 'upload_file'

    def get(self, request, token):
        link, err = self.link_or_error(token)
        if err:
            return err
        return Response(services.page(link.case))

    def put(self, request, token):
        link, err = self.link_or_error(token)
        if err:
            return err
        case = link.case
        if not link_services.can_upload(case):
            return Response({'detail': 'Your documents were already submitted, so the questionnaire is locked. Your agent will contact you if anything is needed.'},
                            status=http.HTTP_400_BAD_REQUEST)
        answers = request.data.get('answers')
        if not isinstance(answers, dict):
            return Response({'detail': 'Nothing to save.'}, status=http.HTTP_400_BAD_REQUEST)
        before = Questionnaire.objects.filter(case=case).values_list('complete', flat=True).first()  # None until the first save
        q, errors = services.save(case, answers)
        if errors:
            return Response({'detail': next(iter(errors.values())), 'errors': errors}, status=http.HTTP_400_BAD_REQUEST)
        if before is None or before != q.complete:
            audit.record(request, 'questionnaire.save', 'Client finished the questionnaire' if q.complete else 'Client saved the questionnaire', case.case_id, user=None, label=f'Client · {case.lead.name}')
        return Response(services.page(case))


class CaseQuestionnaireView(APIView):
    """The team reads a case's questionnaire. SSNs are masked; a full view is a separate, logged step."""

    def get(self, request, case_id):
        if request.user.role not in READ_ROLES:
            raise PermissionDenied('Your role cannot open the questionnaire.')
        case = get_case(request, case_id)
        reveal = request.query_params.get('reveal') == '1'
        if reveal and request.user.role not in REVEAL_ROLES:
            raise PermissionDenied('Your role cannot see full SSN numbers.')
        view = services.staff_view(case, reveal)
        if reveal:
            audit.record(request, 'questionnaire.reveal', 'Viewed full SSN numbers in the questionnaire', f'{case.case_id} · {case.lead.name}', result='alert')
        else:
            audit.record(request, 'questionnaire.view', 'Viewed the questionnaire', f'{case.case_id} · {case.lead.name}')
        link_questions = [{'label': q.label, 'kind': q.kind, 'required': q.required, 'value': q.value, 'answered_at': q.answered_at} for q in case.questions.all()]
        return Response({'questionnaire': view, 'can_reveal': request.user.role in REVEAL_ROLES, 'link_questions': link_questions})


# ---- the client's own portal sheet ----
from django.utils import timezone  # noqa: E402
from rest_framework.parsers import MultiPartParser  # noqa: E402

import xlsxio  # noqa: E402
from accounts.roleperms import has  # noqa: E402
from leads.permissions import can  # noqa: E402
from cases.models import CaseEvent, CaseStatus  # noqa: E402
from portal.data import IsClient, own_cases  # noqa: E402
from work.models import Notification  # noqa: E402

from . import sheet  # noqa: E402

EDITABLE_UNTIL = (CaseStatus.FILED, CaseStatus.CLOSED)  # the sheet can be changed any time before the return is filed


def my_case(user):
    case = own_cases(user).exclude(status=CaseStatus.CLOSED).first()
    if not case:
        raise PermissionDenied('You have no open case yet. Your agent will open it and you can fill the sheet then.')
    return case


def editable(case):
    return case.status not in EDITABLE_UNTIL


def tell_the_team(case, text):
    """A change after the documents were sent is news for the agent and the CPA; one line in the history per ten minutes at most."""
    now = timezone.now()
    last = CaseEvent.objects.filter(case=case, by_client=True, kind='sheet').order_by('-at').first()
    if not last or (now - last.at).total_seconds() > 600:
        CaseEvent.objects.create(case=case, kind='sheet', by_client=True, at=now, text=text)
        if case.status != CaseStatus.LINK_SHARED:
            for who in {case.review_cpa, case.exec_cpa} - {None}:  # the agent hears about it through the client activity notice
                Notification.objects.create(recipient=who, text=f'{case.lead.name} updated their tax notes sheet', lead=case.lead)


class MySheetView(APIView):
    allow_clients = True
    permission_classes = APIView.permission_classes + [IsClient]

    def get(self, request):
        case = my_case(request.user)
        return Response({**services.page(case), 'case_id': case.case_id, 'tax_year': case.tax_year, 'editable': editable(case)})

    def put(self, request):
        case = my_case(request.user)
        if not editable(case):
            return Response({'detail': 'Your return is already filed, so the sheet is locked. Tell our support team if something changed.'}, status=http.HTTP_400_BAD_REQUEST)
        answers = request.data.get('answers')
        if not isinstance(answers, dict):
            return Response({'detail': 'Nothing to save.'}, status=http.HTTP_400_BAD_REQUEST)
        q, errors = services.save(case, answers)
        if errors:
            return Response({'detail': next(iter(errors.values())), 'errors': errors}, status=http.HTTP_400_BAD_REQUEST)
        audit.record(request, 'questionnaire.save', 'Client saved the tax notes sheet', case.case_id)
        tell_the_team(case, 'Client updated the tax notes sheet')
        from portal.activity import record
        record('details', case.lead, case)
        return Response({**services.page(case), 'case_id': case.case_id, 'tax_year': case.tax_year, 'editable': True})


class MySheetExportView(APIView):
    allow_clients = True
    permission_classes = APIView.permission_classes + [IsClient]

    def get(self, request):
        case = my_case(request.user)
        audit.record(request, 'questionnaire.export', 'Client downloaded their tax notes sheet', case.case_id)
        return xlsxio.response(sheet.build(case), f'taxpolis_tax_notes_{case.tax_year}.xlsx')


class MySheetImportView(APIView):
    """Upload the filled-in Excel sheet. Every row is checked; if anything is wrong nothing is saved and the problems are listed."""

    allow_clients = True
    permission_classes = APIView.permission_classes + [IsClient]
    parser_classes = [MultiPartParser]

    def post(self, request):
        case = my_case(request.user)
        if not editable(case):
            return Response({'detail': 'Your return is already filed, so the sheet is locked.'}, status=http.HTTP_400_BAD_REQUEST)
        f = request.FILES.get('file')
        if not f:
            return Response({'detail': 'Choose the Excel file you filled in.'}, status=http.HTTP_400_BAD_REQUEST)
        try:
            incoming = sheet.parse(f.read(), f.name)
        except sheet.SheetProblem as err:
            return Response({'detail': str(err)}, status=http.HTTP_400_BAD_REQUEST)
        q, errors = services.save(case, incoming)
        if errors:
            return Response({'detail': f'{len(errors)} answer{"s" if len(errors) > 1 else ""} need fixing. Nothing was saved.', 'problems': list(errors.values())[:30]}, status=http.HTTP_400_BAD_REQUEST)
        audit.record(request, 'questionnaire.import', 'Client uploaded their filled tax notes sheet', case.case_id)
        tell_the_team(case, 'Client updated the tax notes sheet (Excel)')
        from portal.activity import record
        record('details', case.lead, case, 'Excel')
        return Response({**services.page(case), 'case_id': case.case_id, 'tax_year': case.tax_year, 'editable': True})


def note_by_agent(case, by):
    """The agent took details on a call: one line in the case history per ten minutes at most, and the CPAs hear about it once the
    case is past the link stage. Returns True when a new line was written."""
    now = timezone.now()
    last = CaseEvent.objects.filter(case=case, kind='sheet', by=by, by_client=False).order_by('-at').first()
    if last and (now - last.at).total_seconds() <= 600:
        return False
    CaseEvent.objects.create(case=case, kind='sheet', by=by, by_client=False, at=now, text=f'{by.full_name} filled in the questionnaire with the client')
    if case.status != CaseStatus.LINK_SHARED:
        for who in {case.review_cpa, case.exec_cpa} - {None}:
            Notification.objects.create(recipient=who, text=f'{by.full_name} updated {case.lead.name}’s questionnaire', lead=case.lead)
    return True


class AgentFillView(APIView):
    """The agent takes the client's details on a call and fills in the questionnaire for them: the same questions, checks and
    encrypted storage as the client's own page. Allowed for whoever may make document links for this client (the agent on the
    lead, and the Owner). SSNs show masked here too; typing a new number replaces the saved one."""

    def _case(self, request, case_id):
        if request.user.role == Role.CALLER:
            # A lead can be reassigned after its case was opened. The lead page
            # shows Take details to the new owner, while the case's original
            # `agent` remains unchanged. Resolve through current lead ownership
            # and continue to honor the team's closed-case visibility rule.
            from visibility.rules import hide_closed
            visible = hide_closed(request.user, Case.objects.select_related('lead'))
            case = get_object_or_404(visible.filter(lead__owner=request.user), case_id=case_id.upper())
        else:
            case = get_case(request, case_id)
        if request.user.role not in FILL_ROLES and not can(request.user, 'link', case.lead):
            raise PermissionDenied('Your role cannot fill in the questionnaire for a client.')
        return case

    def _page(self, case):
        return {**services.page(case), 'case_id': case.case_id, 'client': case.lead.name, 'editable': editable(case), 'skipped': case.details_skip}

    def get(self, request, case_id):
        case = self._case(request, case_id)
        audit.record(request, 'questionnaire.agent_open', 'Opened the questionnaire to fill it in with the client', f'{case.case_id} · {case.lead.name}')
        return Response(self._page(case))

    def put(self, request, case_id):
        case = self._case(request, case_id)
        if not editable(case):
            return Response({'detail': 'This return is already filed, so the questionnaire is locked.'}, status=http.HTTP_400_BAD_REQUEST)
        answers = request.data.get('answers')
        if not isinstance(answers, dict):
            return Response({'detail': 'Nothing to save.'}, status=http.HTTP_400_BAD_REQUEST)
        q, errors = services.save(case, answers)
        if errors:
            return Response({'detail': next(iter(errors.values())), 'errors': errors}, status=http.HTTP_400_BAD_REQUEST)
        if note_by_agent(case, request.user):
            audit.record(request, 'questionnaire.agent_save', 'Filled in the questionnaire for the client', f'{case.case_id} · {case.lead.name}')
        return Response(self._page(case))


class AgentSkipView(AgentFillView):
    """Take details is not compulsory: the agent may skip it with a reason (for example "Returning client, we have last year's details").
    The case then moves on without the questionnaire and the team fills it in. POST {reason} skips, DELETE undoes it."""

    http_method_names = ['post', 'delete']

    def post(self, request, case_id):
        case = self._case(request, case_id)
        reason = str(request.data.get('reason') or '').strip()[:300]
        if not reason:
            return Response({'detail': 'Write why the details are not being taken.'}, status=http.HTTP_400_BAD_REQUEST)
        case.details_skip = {'reason': reason, 'by': request.user.full_name, 'at': timezone.now().isoformat()}
        case.save(update_fields=['details_skip'])
        CaseEvent.objects.create(case=case, kind='sheet', by=request.user, at=timezone.now(), text=f'Details skipped by {request.user.full_name}: {reason}')
        audit.record(request, 'questionnaire.skip', 'Skipped taking the client details', f'{case.case_id} · {case.lead.name} · {reason}')
        return Response(self._page(case))

    def delete(self, request, case_id):
        case = self._case(request, case_id)
        if case.details_skip:
            case.details_skip = None
            case.save(update_fields=['details_skip'])
            CaseEvent.objects.create(case=case, kind='sheet', by=request.user, at=timezone.now(), text=f'{request.user.full_name} undid skipping the details')
            audit.record(request, 'questionnaire.unskip', 'Undid skipping the client details', f'{case.case_id} · {case.lead.name}')
        return Response(self._page(case))


class AgentSheetExportView(AgentFillView):
    """Whoever may take the details can download the questionnaire as Excel, to fill in or send to the client. SSNs are masked."""

    http_method_names = ['get']

    def get(self, request, case_id):
        case = self._case(request, case_id)
        audit.record(request, 'questionnaire.export', 'Downloaded the tax notes sheet (Excel) to take the details', f'{case.case_id} · {case.lead.name}')
        return xlsxio.response(sheet.build(case), f'{case.case_id}_tax_notes_{case.tax_year}.xlsx')


class AgentSheetImportView(AgentFillView):
    """Upload a filled questionnaire Excel for the client (the same sheet and checks as the client's own upload).
    If any answer is wrong nothing is saved and the problems are listed."""

    http_method_names = ['post']
    parser_classes = [MultiPartParser]

    def post(self, request, case_id):
        case = self._case(request, case_id)
        if not editable(case):
            return Response({'detail': 'This return is already filed, so the questionnaire is locked.'}, status=http.HTTP_400_BAD_REQUEST)
        f = request.FILES.get('file')
        if not f:
            return Response({'detail': 'Choose the filled questionnaire Excel file.'}, status=http.HTTP_400_BAD_REQUEST)
        try:
            incoming = sheet.parse(f.read(), f.name)
        except sheet.SheetProblem as err:
            return Response({'detail': str(err)}, status=http.HTTP_400_BAD_REQUEST)
        q, errors = services.save(case, incoming)
        if errors:
            return Response({'detail': f'{len(errors)} answer{"s" if len(errors) > 1 else ""} need fixing. Nothing was saved.', 'problems': list(errors.values())[:30]}, status=http.HTTP_400_BAD_REQUEST)
        CaseEvent.objects.create(case=case, kind='sheet', by=request.user, at=timezone.now(), text=f'{request.user.full_name} uploaded the questionnaire Excel for the client')
        audit.record(request, 'questionnaire.agent_import', 'Uploaded the questionnaire Excel for the client', f'{case.case_id} · {case.lead.name}')
        return Response(self._page(case))


class CaseSheetExportView(APIView):
    """The team downloads a case's tax notes sheet as Excel (the Roles switch 'Tax sheet Excel'). SSNs are masked. The download is logged."""

    def get(self, request, case_id):
        if request.user.role != Role.OWNER and not has(request.user, 'data.cdfxl'):
            raise PermissionDenied('Your role cannot download the tax sheet.')
        case = get_case(request, case_id)
        audit.record(request, 'questionnaire.export', 'Downloaded the tax notes sheet (Excel)', f'{case.case_id} · {case.lead.name}', result='alert')
        return xlsxio.response(sheet.build(case), f'{case.case_id}_tax_notes_{case.tax_year}.xlsx')
