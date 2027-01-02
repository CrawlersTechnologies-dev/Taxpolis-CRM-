from rest_framework import serializers, status as http
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from signin.tokens import issue_token

from . import auth, signup

SENT = {'status': 'sent', 'detail': 'If that email belongs to a Taxpolis client, we have sent a sign-in code and link.'}


class RequestSerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=254)


class VerifySerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=254, required=False)
    code = serializers.RegexField(r'^\d{6}$', required=False, error_messages={'invalid': 'Enter the 6-digit code.'})
    token = serializers.CharField(max_length=200, required=False)

    def validate(self, data):
        if not data.get('token') and not (data.get('email') and data.get('code')):
            raise serializers.ValidationError('Enter your email and the 6-digit code.')
        return data


class RequestCodeView(APIView):
    """Step 1: the client types their email. The answer is the same for everyone."""

    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        s = RequestSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        try:
            auth.request_code(request, s.validated_data['email'])
        except auth.Throttled as err:
            return Response({'detail': str(err), 'retry_after': err.retry_after}, status=http.HTTP_429_TOO_MANY_REQUESTS)
        return Response(SENT)


class VerifyView(APIView):
    """Step 2: the 6-digit code (with the email) or the link's token. Issues the client's login token."""

    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        s = VerifySerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        try:
            profile = auth.verify_link(request, d['token']) if d.get('token') else auth.verify_code(request, d['email'], d['code'])
        except auth.Refused as err:
            body = {'detail': str(err)}
            if err.tries_left is not None:
                body['tries_left'] = err.tries_left
            return Response(body, status=err.http_status)
        token, expires = issue_token(profile, aal='aal1', amr=['email_otp'])
        return Response({'token': token, 'expires_at': expires, 'role': profile.role})


class SignupRequestView(APIView):
    """Sign-up step 1: the form. Emails a code. The answer is the same for every email."""

    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        try:
            signup.request_code(request, request.data)
        except signup.Invalid as err:
            return Response({'detail': str(err), 'field': err.field}, status=http.HTTP_400_BAD_REQUEST)
        except auth.Throttled as err:
            return Response({'detail': str(err), 'retry_after': err.retry_after}, status=http.HTTP_429_TOO_MANY_REQUESTS)
        return Response({'status': 'sent', 'detail': 'If those details are right, we have emailed you a confirmation code.'})


class SignupVerifyView(APIView):
    """Sign-up step 2: the emailed code. Creates the account and signs the client in."""

    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        s = VerifySerializer(data={'email': request.data.get('email'), 'code': request.data.get('code')})
        s.is_valid(raise_exception=True)
        try:
            profile = signup.verify(request, s.validated_data['email'], s.validated_data['code'])
        except auth.Refused as err:
            body = {'detail': str(err)}
            if err.tries_left is not None:
                body['tries_left'] = err.tries_left
            return Response(body, status=err.http_status)
        token, expires = issue_token(profile, aal='aal1', amr=['email_otp'])
        return Response({'token': token, 'expires_at': expires, 'role': profile.role})


class SignupOfferView(APIView):
    """What the sign-up screens may promise: the referred-friend discount from Referral rules (no other bonus)."""

    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        from billing.models import ReferralRule
        r = ReferralRule.objects.filter(pk=1).first() or ReferralRule()
        off = r.friend_off or 0
        return Response({'friend_off': f'{off:.0f}' if off == int(off) else f'{off:.2f}', 'headline': r.headline, 'sub': r.sub})


class SignupFeedbackView(APIView):
    """The last sign-up screen: how was signing up? (love, better, hate, and an optional note). Kept for the Owner."""

    allow_clients = True

    def get_permissions(self):
        from .data import IsClient
        return super().get_permissions() + [IsClient()]

    def post(self, request):
        from .models import Signup
        from .onboarding import RATINGS
        rating = request.data.get('rating')
        if rating not in RATINGS:
            return Response({'detail': 'Choose one of the three.'}, status=http.HTTP_400_BAD_REQUEST)
        su = Signup.objects.filter(lead__email_key=request.user.email).first()
        if su:
            su.feedback, su.feedback_note = rating, str(request.data.get('note') or '').strip()[:300]
            su.save(update_fields=['feedback', 'feedback_note'])
        return Response({'ok': True})
