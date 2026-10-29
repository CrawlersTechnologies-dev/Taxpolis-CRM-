from rest_framework.response import Response
from rest_framework.views import APIView

from cases.serializers import CaseDetailSerializer
from cases.views import get_case

from . import services


class FilingAction(APIView):
    def respond(self, request, case_id, **extra):
        data = CaseDetailSerializer(get_case(request, case_id)).data
        data.update(extra)
        return Response(data)


class FileView(FilingAction):
    def post(self, request, case_id):
        d = request.data
        services.file_return(request, get_case(request, case_id), request.user, d.get('refund_status'), bool(d.get('paper')),
                             bool(d.get('e_filed')), bool(d.get('copy_shared')))
        return self.respond(request, case_id)


class IrsView(FilingAction):
    def post(self, request, case_id):
        services.set_irs(request, get_case(request, case_id), request.user, request.data.get('part'), request.data.get('status'))
        return self.respond(request, case_id)


class InformView(FilingAction):
    def post(self, request, case_id):
        emailed = services.inform_client(request, get_case(request, case_id), request.user)
        return self.respond(request, case_id, email_sent=emailed)
