import uuid

from django.db import models

from accounts.models import Profile
from securedata.fields import EncryptedTextField


class EmailCode(models.Model):
    """One emailed sign-in code, after a valid Google sign-in.

    Only a keyed hash of the code is kept. It works once, for 10 minutes,
    and locks after 5 wrong tries (see signin/codes.py).
    """

    # Random and unguessable: the browser sends it back with the code.
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    profile = models.ForeignKey(Profile, on_delete=models.CASCADE, related_name='+')
    # The Google account that signed in; linked to the Profile when the code is right.
    google_sub = models.CharField(max_length=64)
    code_hash = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    wrong_tries = models.PositiveSmallIntegerField(default=0)
    used_at = models.DateTimeField(null=True, blank=True)
    locked_at = models.DateTimeField(null=True, blank=True)
    # A newer code for the same person replaces this one.
    replaced = models.BooleanField(default=False)

    class Meta:
        ordering = ['-created_at']


class AuthEvent(models.Model):
    """One line in the sign-in log: every Google check, code sent, right or
    wrong code, lock and resend. Never holds a code, token or password.
    Feeds the Audit log in Phase C."""

    class Kind(models.TextChoices):
        GOOGLE_OK = 'google_ok', 'Google sign-in accepted'
        GOOGLE_REJECTED = 'google_rejected', 'Google sign-in refused'
        OTP_SENT = 'otp_sent', 'Code emailed'
        OTP_RESENT = 'otp_resent', 'Code emailed again'
        OTP_OK = 'otp_ok', 'Correct code'
        OTP_WRONG = 'otp_wrong', 'Wrong code'
        OTP_EXPIRED = 'otp_expired', 'Expired code used'
        OTP_LOCKED = 'otp_locked', 'Locked after wrong codes'
        RATE_LIMITED = 'rate_limited', 'Too many requests'
        SIGNED_IN = 'signed_in', 'Signed in'
        STAFF_ADDED = 'staff_added', 'Staff member added'
        # The client portal's own sign-in (an emailed code or link, no Google). Kept apart from the staff kinds.
        CLIENT_REQUEST = 'client_request', 'Client asked for a sign-in code'
        CLIENT_CODE_SENT = 'client_code_sent', 'Client code emailed'
        CLIENT_CODE_WRONG = 'client_code_wrong', 'Client wrong code'
        CLIENT_LOCKED = 'client_locked', 'Client locked after wrong codes'
        CLIENT_SIGNED_IN = 'client_signed_in', 'Client signed in'
        # The authenticator-app step after Google and the emailed code.
        TOTP_OK = 'totp_ok', 'Authenticator code accepted'
        TOTP_WRONG = 'totp_wrong', 'Wrong authenticator code'
        TOTP_LOCKED = 'totp_locked', 'Locked after wrong authenticator codes'
        TOTP_ENROLLED = 'totp_enrolled', 'Authenticator app set up'
        TOTP_RESET = 'totp_reset', 'Authenticator app reset by the Owner'
        RECOVERY_USED = 'recovery_used', 'Recovery code used'

    kind = models.CharField(max_length=30, choices=Kind.choices, db_index=True)
    email = models.EmailField(blank=True, db_index=True)
    profile = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    detail = models.CharField(max_length=300, blank=True)
    ip = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=300, blank=True)
    at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-at', '-id']

    def __str__(self):
        return f'{self.at:%Y-%m-%d %H:%M} {self.get_kind_display()} {self.email}'


class TotpDevice(models.Model):
    """A staff member's authenticator app. The secret is stored encrypted; it is confirmed once they type a first correct code."""

    profile = models.OneToOneField(Profile, on_delete=models.CASCADE, related_name='totp')
    secret = EncryptedTextField()
    confirmed_at = models.DateTimeField(null=True, blank=True)
    last_step = models.BigIntegerField(default=0)  # the newest 30-second step already used, so one code can't be used twice
    created_at = models.DateTimeField(auto_now_add=True)


class RecoveryCode(models.Model):
    """A single-use backup code for when the phone is lost. Only a keyed hash is stored."""

    profile = models.ForeignKey(Profile, on_delete=models.CASCADE, related_name='+')
    code_hash = models.CharField(max_length=64)
    used_at = models.DateTimeField(null=True, blank=True)


class SecuritySetting(models.Model):
    """Rules the Owner sets for everyone (the row with id 1)."""

    require_totp = models.BooleanField(default=False)

    @classmethod
    def get(cls):
        return cls.objects.get_or_create(pk=1)[0]
