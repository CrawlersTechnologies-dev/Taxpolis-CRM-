from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from cases.serializers import CaseDetailSerializer
from cases.views import get_case

from . import services


class StartSerializer(serializers.Serializer):
    summary = serializers.CharField(allow_blank=True, max_length=1000)
    instructions = serializers.CharField(allow_blank=True, max_length=500)


class ContactSerializer(serializers.Serializer):
    channel = serializers.CharField(max_length=20)
    note = serializers.CharField(allow_blank=True, max_length=300)


class SignedSerializer(serializers.Serializer):
    name = serializers.CharField(allow_blank=True, max_length=150)
    via = serializers.CharField(max_length=20)


class _Step(APIView):
    """One step of the signature process. Answers with the refreshed case, like the other case actions."""

    serializer = None

    def run(self, request, case, data):
        raise NotImplementedError

    def post(self, request, case_id):
        case = get_case(request, case_id)
        data = {}
        if self.serializer:
            s = self.serializer(data=request.data)
            s.is_valid(raise_exception=True)
            data = s.validated_data
        self.run(request, case, data)
        return Response(CaseDetailSerializer(get_case(request, case_id)).data)


class StartView(_Step):
    serializer = StartSerializer

    def run(self, request, case, d):
        services.start(request, case, request.user, d['summary'], d['instructions'])


class ContactView(_Step):
    serializer = ContactSerializer

    def run(self, request, case, d):
        services.contact(request, case, request.user, d['channel'], d['note'])


class SignedView(_Step):
    serializer = SignedSerializer

    def run(self, request, case, d):
        services.record_signed(request, case, request.user, d['name'], d['via'])


class VerifyView(_Step):
    def run(self, request, case, d):
        services.verify(request, case, request.user)


class UnlockView(_Step):
    def run(self, request, case, d):
        services.unlock(request, case, request.user, request.data.get('how'))


# ---- the client's own signing page ----
from rest_framework import status as http  # noqa: E402

from portal.data import IsClient, own_cases  # noqa: E402

FORM_TEXT = ('I declare that I have examined my {year} return and accompanying schedules and, to the best of my knowledge, they are true, correct and complete. '
             'I authorise Taxpolis to file it electronically with the IRS.')


class MySignatureView(APIView):
    """GET: what the client is asked to sign. POST {name, agree}: sign it."""

    allow_clients = True
    permission_classes = APIView.permission_classes + [IsClient]

    def _case(self, request, case_id):
        case = own_cases(request.user).filter(case_id=str(case_id).upper()).select_related('signature').first()
        if not case or not hasattr(case, 'signature'):
            return None
        return case

    def get(self, request, case_id):
        case = self._case(request, case_id)
        if not case:
            return Response({'detail': 'There is nothing to sign on this case.'}, status=http.HTTP_404_NOT_FOUND)
        sig = case.signature
        return Response({'status': sig.status, 'can_sign': case.status == 'esign' and sig.status == 'sent' and not sig.locked_at, 'locked': bool(sig.locked_at),
                         'tries_left': max(0, services.MAX_WRONG_NAMES - sig.wrong_names), 'summary': sig.work_summary, 'tax_year': case.tax_year, 'return_type': case.return_type,
                         'text': FORM_TEXT.format(year=case.tax_year), 'signed_at': sig.signed_at})

    def post(self, request, case_id):
        case = self._case(request, case_id)
        if not case:
            return Response({'detail': 'There is nothing to sign on this case.'}, status=http.HTTP_404_NOT_FOUND)
        try:
            services.portal_sign(request, case, request.data.get('name'), request.data.get('agree'))
        except services.SigningRefused as err:
            body = {'detail': str(err), 'locked': err.locked}
            if err.tries_left is not None:
                body['tries_left'] = err.tries_left
            return Response(body, status=http.HTTP_423_LOCKED if err.locked else http.HTTP_400_BAD_REQUEST)
        return self.get(request, case_id)
