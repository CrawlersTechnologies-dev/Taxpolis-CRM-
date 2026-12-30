from django.db import transaction
from rest_framework import serializers, status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Profile, Role

from . import codes, totp_views
from .google import GoogleTokenError, verify_google_token
from .log import log_event
from .models import AuthEvent
from .tokens import issue_token

NOT_ON_LIST = 'This Google account isn’t on the Taxpolis team list. Ask the Owner to add you.'


class GoogleTokenSerializer(serializers.Serializer):
    credential = serializers.CharField(max_length=5000)


class GoogleSignInView(APIView):
    """Step 1 of staff sign-in: check the Google ID token, then email a code.

    No login token is issued here; that only happens after the code is
    checked (POST /api/auth/verify-otp/).
    """

    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        s = GoogleTokenSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        try:
            claims = verify_google_token(s.validated_data['credential'])
        except GoogleTokenError as err:
            log_event(request, AuthEvent.Kind.GOOGLE_REJECTED, detail=f'invalid token · {err}')
            return Response({'detail': 'Google sign-in didn’t work. Try again.'}, status=status.HTTP_401_UNAUTHORIZED)

        email = claims['email'].strip().lower()
        profile = Profile.objects.filter(email=email).exclude(role=Role.CLIENT).first()
        # Unknown, deactivated or a different Google account: the same answer, so
        # nobody can find out who is on the team list by trying addresses.
        reason = (
            'not on the team list' if not profile else
            'deactivated' if profile.status == Profile.Status.DEACTIVATED else
            'a different Google account is linked' if profile.google_sub and profile.google_sub != claims['sub'] else
            None
        )
        if reason:
            log_event(request, AuthEvent.Kind.GOOGLE_REJECTED, email=email, profile=profile, detail=reason)
            return Response({'detail': NOT_ON_LIST}, status=status.HTTP_403_FORBIDDEN)

        log_event(request, AuthEvent.Kind.GOOGLE_OK, email=email, profile=profile,
                  detail='Workspace: ' + claims['hd'] if claims.get('hd') else 'personal Google account')
        try:
            record = codes.send_code(request, profile, claims['sub'])
        except codes.TooSoon as err:
            log_event(request, AuthEvent.Kind.RATE_LIMITED, email=email, profile=profile, detail=str(err))
            return Response({'detail': str(err), 'retry_after': err.retry_after},
                            status=status.HTTP_429_TOO_MANY_REQUESTS)
        return Response(code_sent_json(record))


def code_sent_json(record):
    return {
        'status': 'otp_required',
        'challenge_id': str(record.id),
        'email': codes.mask_email(record.profile.email),
        'expires_in': codes.CODE_MINUTES * 60,
        'resend_in': 60,
    }


def problem_response(err):
    body = {'detail': str(err)}
    if err.tries_left is not None:
        body['tries_left'] = err.tries_left
    if err.retry_after is not None:
        body['retry_after'] = err.retry_after
    return Response(body, status=err.http_status)


class VerifyCodeSerializer(serializers.Serializer):
    challenge_id = serializers.CharField(max_length=64)
    code = serializers.RegexField(r'^\d{6}$', error_messages={'invalid': 'Enter the 6-digit code.'})


class VerifyCodeView(APIView):
    """Step 2 of staff sign-in: check the emailed code, then issue the login token."""

    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        s = VerifyCodeSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        with transaction.atomic():
            try:
                record = codes.check_code(request, s.validated_data['challenge_id'], s.validated_data['code'])
            except codes.CodeProblem as err:
                # Caught inside the transaction, so the wrong-try count and the
                # log entry are saved, not rolled back.
                problem = err
            else:
                problem = None
        if problem:
            return problem_response(problem)
        profile = record.profile
        try:
            more = totp_views.next_step(profile)  # an authenticator code (or first-time setup) comes before the login token
        except totp_views.NotSetUp:
            return Response({'detail': totp_views.NOT_SET_UP}, status=403)
        if more:
            return Response(more)
        token, expires = issue_token(profile)
        log_event(request, AuthEvent.Kind.SIGNED_IN, email=profile.email, profile=profile,
                  detail='Google + emailed code')
        return Response({'token': token, 'expires_at': expires, 'role': profile.role})


class ResendCodeSerializer(serializers.Serializer):
    challenge_id = serializers.CharField(max_length=64)


class ResendCodeView(APIView):
    """Email a fresh code for the same Google sign-in (1 a minute, 5 an hour)."""

    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        s = ResendCodeSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        try:
            record = codes.resend_code(request, s.validated_data['challenge_id'])
        except codes.CodeProblem as err:
            return problem_response(err)
        except codes.TooSoon as err:
            log_event(request, AuthEvent.Kind.RATE_LIMITED, detail=str(err))
            return Response({'detail': str(err), 'retry_after': err.retry_after},
                            status=status.HTTP_429_TOO_MANY_REQUESTS)
        return Response(code_sent_json(record))
