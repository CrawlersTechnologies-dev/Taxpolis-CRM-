import uuid

from django.db import models

from accounts.models import Profile


class ClientCode(models.Model):
    """One emailed client sign-in: a 6-digit code and a link, both for the same sign-in.

    Only keyed hashes are kept. It works once, for 15 minutes, and locks after 5 wrong codes."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    profile = models.ForeignKey(Profile, on_delete=models.CASCADE, related_name='+')
    code_hash = models.CharField(max_length=64)
    link_hash = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    wrong_tries = models.PositiveSmallIntegerField(default=0)
    used_at = models.DateTimeField(null=True, blank=True)
    locked_at = models.DateTimeField(null=True, blank=True)
    replaced = models.BooleanField(default=False)

    class Meta:
        ordering = ['-created_at']


class PortalSettings(models.Model):
    """What clients get in their portal (one row, id 1). The Owner changes it on Admin → Client portal."""

    hidden_sections = models.JSONField(default=list, blank=True)  # section keys the Owner turned off
    pages_off = models.JSONField(default=list, blank=True)  # sidebar page keys the Owner turned off


class PortalBanner(models.Model):
    """A notice shown at the top of clients' portals, for everyone or for clients in a certain situation."""

    title = models.CharField(max_length=80)
    text = models.CharField(max_length=300)
    tone = models.CharField(max_length=10, default='blue')
    audience = models.CharField(max_length=10, default='all')
    starts = models.DateField(null=True, blank=True)
    ends = models.DateField(null=True, blank=True)
    link = models.URLField(max_length=300, blank=True)
    link_text = models.CharField(max_length=40, blank=True)
    on = models.BooleanField(default=True)

    class Meta:
        ordering = ['-id']


class SignupRequest(models.Model):
    """Someone filled in the sign-up form and has been emailed a code. Nothing else exists for them until the code is entered."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email = models.CharField(max_length=254, db_index=True)
    name = models.CharField(max_length=150)
    phone = models.CharField(max_length=30)
    country = models.CharField(max_length=2)
    visa = models.CharField(max_length=20)
    state = models.CharField(max_length=40, default='Other')
    consent = models.BooleanField(default=False)
    ref = models.CharField(max_length=30, blank=True)
    answers = models.JSONField(default=dict, blank=True)  # the onboarding answers (portal/onboarding.py); no SSN, bank or salary
    ip = models.GenericIPAddressField(null=True, blank=True)
    code_hash = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    wrong_tries = models.PositiveSmallIntegerField(default=0)
    used_at = models.DateTimeField(null=True, blank=True)
    locked_at = models.DateTimeField(null=True, blank=True)
    replaced = models.BooleanField(default=False)


class Signup(models.Model):
    """A client who created their own portal account: what they agreed to, and whether Admin has looked at it yet."""

    lead = models.OneToOneField('leads.Lead', on_delete=models.CASCADE, related_name='signup')
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    country = models.CharField(max_length=2, default='US')
    consent = models.BooleanField(default=False)  # agreed to be contacted by call, WhatsApp and SMS
    terms_version = models.CharField(max_length=20, blank=True)
    ref_code = models.CharField(max_length=30, blank=True)
    new_lead = models.BooleanField(default=True)  # False when they matched a lead already on file
    seen = models.BooleanField(default=False)
    answers = models.JSONField(default=dict, blank=True)  # the onboarding answers, copied into the questionnaire when the case opens
    feedback = models.CharField(max_length=10, blank=True)  # love | better | hate, from the last sign-up screen
    feedback_note = models.CharField(max_length=300, blank=True)


from .activity import ClientActivity  # noqa: E402,F401  (the activity log table)


class InboxSeen(models.Model):
    """When the client last opened their inbox; anything newer counts as unread."""

    profile = models.OneToOneField(Profile, on_delete=models.CASCADE, related_name='+')
    at = models.DateTimeField()


class ClientInvite(models.Model):
    """A portal login invite the Owner sent to a client's email (the client signs in with an emailed code, no password)."""

    lead = models.ForeignKey('leads.Lead', on_delete=models.CASCADE, related_name='portal_invites')
    email = models.EmailField()
    sent_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    sent_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-sent_at']
