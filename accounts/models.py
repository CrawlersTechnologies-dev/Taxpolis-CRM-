from django.db import models


class Role(models.TextChoices):
    # Roles from the prototype (reference/Taxpolis-CRM-v2_6.html, ROLES).
    OWNER = 'owner', 'Owner (Admin)'
    CALLER = 'caller', 'Agent'
    PROCESS = 'process', 'Process team'
    CPA = 'cpa', 'CPA'
    BILLING = 'billing', 'Billing team'
    SUPPORT = 'support', 'Support team'
    COMPLIANCE = 'compliance', 'Compliance'
    HR = 'hr', 'HR / Manager'
    CLIENT = 'client', 'Client'


class Profile(models.Model):
    """One row per person allowed in. The role here is the only role we trust.

    Staff are added by the Owner by email (status "invited") and become
    "active" at their first Google sign-in with the emailed code.
    """

    class Status(models.TextChoices):
        INVITED = 'invited', 'Invited'
        ACTIVE = 'active', 'Active'
        # Blocks sign-in without deleting the account or its history.
        DEACTIVATED = 'deactivated', 'Deactivated'

    # The user's id in Supabase Auth, for the older password sign-in.
    supabase_user_id = models.UUIDField(unique=True, null=True, blank=True)
    # Google's id for the account ("sub"), linked at the first successful
    # Google sign-in; after that only this Google account can sign in as them.
    google_sub = models.CharField(max_length=64, unique=True, null=True, blank=True)
    email = models.EmailField(unique=True)
    full_name = models.CharField(max_length=150)
    # No default: every account must be given a role on purpose.
    role = models.CharField(max_length=20, choices=Role.choices)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVE, db_index=True)
    invited_by = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        # One spelling per address, so "Sudeep@…" and "sudeep@…" are the same person.
        self.email = (self.email or '').strip().lower()
        super().save(*args, **kwargs)

    class Meta:
        ordering = ['full_name']

    def __str__(self):
        return f'{self.full_name} ({self.get_role_display()})'

    @property
    def is_staff_member(self):
        return self.role != Role.CLIENT

    @property
    def can_sign_in(self):
        return self.status != self.Status.DEACTIVATED

    # A Profile is used as DRF's request.user once its token is checked
    # (see accounts/authentication.py), so it answers like a signed-in user.
    is_authenticated = True
    is_anonymous = False
