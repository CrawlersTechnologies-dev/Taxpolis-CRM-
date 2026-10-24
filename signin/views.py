from rest_framework import serializers, status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Profile, Role

from . import codes
from .google import GoogleTokenError, verify_google_token
from .log import log_event
from .models import AuthEvent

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
        return Response({
            'status': 'otp_required',
            'challenge_id': str(record.id),
            'email': codes.mask_email(profile.email),
            'expires_in': codes.CODE_MINUTES * 60,
            'resend_in': 60,
        })
