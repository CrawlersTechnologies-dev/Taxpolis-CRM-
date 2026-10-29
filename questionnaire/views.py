from rest_framework import status as http
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Role
from audit import core as audit
from cases.views import get_case
from doclinks.views import PublicView, services as link_services

from . import services
from .models import Questionnaire

READ_ROLES = (Role.OWNER, Role.PROCESS, Role.CPA, Role.CALLER, Role.SUPPORT)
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
        return Response({'questionnaire': view, 'can_reveal': request.user.role in REVEAL_ROLES})
