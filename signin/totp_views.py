from rest_framework import serializers, status as http
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny, BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Profile, Role
from audit import core as audit

from . import totp
from .log import log_event
from .models import AuthEvent, RecoveryCode, SecuritySetting, TotpDevice
from .tokens import issue_token

LOCKED = 'Too many wrong codes. Try again in 15 minutes.'
MANAGED = 'The Admin sets up and looks after your authenticator. Ask the Admin.'
NOT_SET_UP = 'The Admin hasn’t set up your authenticator yet. Ask the Admin to set it up in Team accounts, then sign in again.'


def managed(profile):
    """Staff don't keep phones at the office, so the Owner sets up (and holds) everyone's authenticator but their own (client's rule, 30 Dec 2026)."""
    return getattr(profile, 'role', None) != Role.OWNER


class NotSetUp(Exception):
    """Sign-in needs an authenticator the Owner hasn't set up for this person yet."""
AMR = ['google', 'email_otp', 'totp']


def next_step(profile):
    """What sign-in needs after the emailed code: an authenticator code, a first-time setup, or nothing (None)."""
    if totp.confirmed(profile):
        return {'status': 'totp_required', 'challenge': totp.make_challenge(profile, 'verify'), 'managed': managed(profile)}
    if SecuritySetting.get().require_totp:
        if managed(profile):
            raise NotSetUp()
        return {'status': 'totp_setup_required', 'challenge': totp.make_challenge(profile, 'setup')}
    return None


def finish(request, profile, detail):
    token, expires = issue_token(profile, amr=AMR)
    log_event(request, AuthEvent.Kind.SIGNED_IN, email=profile.email, profile=profile, detail=detail)
    return {'token': token, 'expires_at': expires, 'role': profile.role}


class ChallengeSerializer(serializers.Serializer):
    challenge = serializers.CharField(max_length=2000)


class CodeSerializer(ChallengeSerializer):
    code = serializers.CharField(max_length=20)


class PublicView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def who(self, request, stage):
        s = self.serializer(data=request.data)
        s.is_valid(raise_exception=True)
        profile = totp.read_challenge(s.validated_data['challenge'], stage)
        if not profile:
            raise ValidationError('This sign-in step expired. Sign in with Google again.')
        return profile, s.validated_data


class VerifyTotpView(PublicView):
    """The authenticator step of sign-in: a 6-digit app code, or a recovery code."""

    serializer = CodeSerializer

    def post(self, request):
        profile, data = self.who(request, 'verify')
        try:
            ok = totp.check_second_step(request, profile, data['code'])
        except totp.Locked:
            return Response({'detail': LOCKED, 'retry_after': totp.LOCK_MINUTES * 60}, status=http.HTTP_429_TOO_MANY_REQUESTS)
        if not ok:
            return Response({'detail': 'That code didn’t match. Check the code in your authenticator app.'}, status=http.HTTP_400_BAD_REQUEST)
        return Response(finish(request, profile, 'Google + emailed code + authenticator'))


class SetupTotpView(PublicView):
    """First-time setup during sign-in (when the Owner requires the app): gives the secret to add to the app."""

    serializer = ChallengeSerializer

    def post(self, request):
        profile, _ = self.who(request, 'setup')
        if managed(profile):
            raise PermissionDenied(MANAGED)
        device = totp.start_setup(profile)
        return Response({'secret': totp.spaced(device.secret), 'uri': totp.uri(profile.email, device.secret)})


class ConfirmTotpView(PublicView):
    serializer = CodeSerializer

    def post(self, request):
        profile, data = self.who(request, 'setup')
        if managed(profile):
            raise PermissionDenied(MANAGED)
        codes = totp.confirm_setup(profile, data['code'])
        if codes is None:
            return Response({'detail': 'That code didn’t match. Check the code in your authenticator app and try again.'}, status=http.HTTP_400_BAD_REQUEST)
        log_event(request, AuthEvent.Kind.TOTP_ENROLLED, email=profile.email, profile=profile)
        return Response({**finish(request, profile, 'Google + emailed code + new authenticator'), 'recovery_codes': codes})


# ---- inside the app: see, set up, back up and turn off your own authenticator ----

class SecurityView(APIView):
    def get(self, request):
        d = totp.confirmed(request.user)
        return Response({'enabled': bool(d), 'since': d.confirmed_at if d else None, 'recovery_left': totp.recovery_left(request.user) if d else 0,
                         'required': SecuritySetting.get().require_totp, 'managed': managed(request.user)})

    def delete(self, request):
        """Turn the authenticator off. Needs a current code, and is refused while the Owner requires it."""
        _own(request)
        if SecuritySetting.get().require_totp:
            raise ValidationError('Your Owner requires the authenticator app for everyone, so it can’t be turned off.')
        if not totp.confirmed(request.user):
            raise ValidationError('The authenticator app is not on.')
        s = CodeSerializerNoChallenge(data=request.data)
        s.is_valid(raise_exception=True)
        try:
            ok = totp.check_second_step(request, request.user, s.validated_data['code'])
        except totp.Locked:
            return Response({'detail': LOCKED}, status=http.HTTP_429_TOO_MANY_REQUESTS)
        if not ok:
            raise ValidationError('That code didn’t match.')
        TotpDevice.objects.filter(profile=request.user).delete()
        RecoveryCode.objects.filter(profile=request.user).delete()
        audit.record(request, 'login.totp.off', 'Turned off their authenticator app')
        return Response(status=http.HTTP_204_NO_CONTENT)


class CodeSerializerNoChallenge(serializers.Serializer):
    code = serializers.CharField(max_length=20)


def _own(request):
    if managed(request.user):
        raise PermissionDenied(MANAGED)


class SecuritySetupView(APIView):
    def post(self, request):
        _own(request)
        try:
            device = totp.start_setup(request.user)
        except ValueError:
            raise ValidationError('The authenticator app is already on. Turn it off first to set up a new phone.')
        return Response({'secret': totp.spaced(device.secret), 'uri': totp.uri(request.user.email, device.secret)})


class SecurityConfirmView(APIView):
    def post(self, request):
        _own(request)
        s = CodeSerializerNoChallenge(data=request.data)
        s.is_valid(raise_exception=True)
        codes = totp.confirm_setup(request.user, s.validated_data['code'])
        if codes is None:
            raise ValidationError('That code didn’t match. Check the code in your authenticator app and try again.')
        log_event(request, AuthEvent.Kind.TOTP_ENROLLED, email=request.user.email, profile=request.user)
        return Response({'recovery_codes': codes})


class NewRecoveryCodesView(APIView):
    """Ten new backup codes (the old ones stop working). Needs a current authenticator code."""

    def post(self, request):
        _own(request)
        if not totp.confirmed(request.user):
            raise ValidationError('Set up the authenticator app first.')
        s = CodeSerializerNoChallenge(data=request.data)
        s.is_valid(raise_exception=True)
        device = totp.confirmed(request.user)
        step = totp.match(device.secret, s.validated_data['code'], device.last_step)
        if not step:
            raise ValidationError('Enter the current 6-digit code from your authenticator app.')
        device.last_step = step
        device.save(update_fields=['last_step'])
        audit.record(request, 'login.recovery.new', 'Made new recovery codes')
        return Response({'recovery_codes': totp.make_recovery_codes(request.user)})


# ---- the Owner's controls ----

class IsOwner(BasePermission):
    message = 'Only the Owner can change security settings.'

    def has_permission(self, request, view):
        return getattr(request.user, 'role', None) == Role.OWNER


class PolicyView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def get(self, request):
        staff = Profile.objects.exclude(role=Role.CLIENT).filter(status='active')
        on = TotpDevice.objects.filter(confirmed_at__isnull=False, profile__in=staff).count()
        return Response({'require_totp': SecuritySetting.get().require_totp, 'enrolled': on, 'staff': staff.count()})

    def put(self, request):
        value = request.data.get('require_totp')
        if not isinstance(value, bool):
            raise ValidationError('Send true or false.')
        setting = SecuritySetting.get()
        if setting.require_totp != value:
            setting.require_totp = value
            setting.save()
            audit.record(request, 'security.totp.policy', 'Required the authenticator app for all staff' if value else 'Stopped requiring the authenticator app',
                         '', result='alert')
        return self.get(request)


class ResetTotpView(APIView):
    """Someone lost their phone: remove their authenticator (and recovery codes) so they can set it up again at their next sign-in."""

    permission_classes = APIView.permission_classes + [IsOwner]

    def post(self, request, profile_id):
        p = Profile.objects.exclude(role=Role.CLIENT).filter(pk=profile_id).first()
        if not p or p.pk == request.user.pk:
            raise ValidationError('Choose another team member.')
        had = TotpDevice.objects.filter(profile=p).delete()[0]
        RecoveryCode.objects.filter(profile=p).delete()
        if had:
            log_event(request, AuthEvent.Kind.TOTP_RESET, email=p.email, profile=p, detail=f'by {request.user.full_name}')
            audit.record(request, 'login.totp.reset', 'Reset a team member’s authenticator app', f'{p.full_name} · {p.email}', result='alert')
        return Response(status=http.HTTP_204_NO_CONTENT)


def _member(request, profile_id):
    p = Profile.objects.exclude(role=Role.CLIENT).exclude(status='deactivated').filter(pk=profile_id).first()  # invited people too: set up when the account is made
    if not p or p.pk == request.user.pk:
        raise ValidationError('Choose another team member who still has access. Set up your own from Security.')
    return p


class StaffTotpSetupView(APIView):
    """The Owner sets up a team member's authenticator on the Owner's own phone (staff have no phones at the office)."""

    permission_classes = APIView.permission_classes + [IsOwner]

    def post(self, request, profile_id):
        p = _member(request, profile_id)
        try:
            device = totp.start_setup(p)
        except ValueError:
            raise ValidationError(f'{p.full_name} already has an authenticator. Reset it first to set up a new one.')
        return Response({'secret': totp.spaced(device.secret), 'uri': totp.uri(p.email, device.secret)})


class StaffTotpConfirmView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def post(self, request, profile_id):
        p = _member(request, profile_id)
        s = CodeSerializerNoChallenge(data=request.data)
        s.is_valid(raise_exception=True)
        codes = totp.confirm_setup(p, s.validated_data['code'])
        if codes is None:
            raise ValidationError('That code didn’t match. Check the code for this person in your authenticator app and try again.')
        log_event(request, AuthEvent.Kind.TOTP_ENROLLED, email=p.email, profile=p, detail=f'set up by {request.user.full_name}')
        audit.record(request, 'login.totp.setup', 'Set up a team member’s authenticator app', f'{p.full_name} · {p.email}', result='alert')
        return Response({'recovery_codes': codes})
