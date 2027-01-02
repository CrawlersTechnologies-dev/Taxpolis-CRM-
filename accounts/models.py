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

    # Google's id for the account ("sub"), linked at the first successful
    # Google sign-in; after that only this Google account can sign in as them.
    google_sub = models.CharField(max_length=64, unique=True, null=True, blank=True)
    email = models.EmailField(unique=True)
    full_name = models.CharField(max_length=150)
    # No default: every account must be given a role on purpose.
    role = models.CharField(max_length=20, choices=Role.choices)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVE, db_index=True)
    invited_by = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    team_lead = models.BooleanField(default=False)  # an Agent, Support or Billing person the Owner made a team lead (extra access)
    # A custom role the Owner made (Roles & permissions → New role). The person keeps `role` = the role it is based on
    # (which team they are in, whose leads and cases they work); the custom role's switches decide what they may do.
    custom_role = models.ForeignKey('accounts.CustomRole', null=True, blank=True, on_delete=models.PROTECT, related_name='members')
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
    # (see signin/authentication.py), so it answers like a signed-in user.
    is_authenticated = True
    is_anonymous = False


class RolePermissions(models.Model):
    """What the Owner changed for one role on the Roles & permissions screen.

    Only differences from how Taxpolis ships the role are stored (see permcatalog.defaults),
    so a role with no row, or an empty one, behaves exactly like the shipped rules.
    """

    role = models.CharField(max_length=20, unique=True, choices=Role.choices)
    changes = models.JSONField(default=dict)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        verbose_name_plural = 'role permissions'

    def __str__(self):
        return f'{self.get_role_display()}: {len(self.changes)} change(s)'


class PhoneVisibility(models.Model):
    """What one team sees of clients' mobile numbers (the Owner sets this on the Mobile numbers screen). No row = the shipped default."""

    role = models.CharField(max_length=20, unique=True, choices=Role.choices)
    mode = models.CharField(max_length=10)  # full, last4 or hidden
    copy_ok = models.BooleanField(null=True, blank=True)  # may this team copy numbers out of the CRM? None = the shipped default
    email_copy_ok = models.BooleanField(null=True, blank=True)  # may this team copy email addresses? None = the same as copy_ok
    signup_answers_ok = models.BooleanField(null=True, blank=True)  # may this team see the answers a client gave in the step-by-step sign-up? None = yes
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')


class CustomRole(models.Model):
    """A role the Owner made on the Roles & permissions screen, like "Senior agent". It is based on a built-in role
    (its members work in that team) and has its own switches: stored, like RolePermissions, as the differences from
    how Taxpolis ships the built-in role."""

    label = models.CharField(max_length=40, unique=True)
    description = models.CharField(max_length=200, blank=True)
    base = models.CharField(max_length=20, choices=Role.choices)
    changes = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['label']

    @property
    def key(self):
        return f'custom{self.pk}'

    def __str__(self):
        return self.label
