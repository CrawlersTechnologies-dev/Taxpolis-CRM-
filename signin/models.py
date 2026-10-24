from django.db import models

from accounts.models import Profile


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
