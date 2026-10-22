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
    """One row per Supabase login. The role here is the only role we trust."""

    # The user's id in Supabase Auth (auth.users.id, the token's "sub" claim).
    supabase_user_id = models.UUIDField(unique=True)
    email = models.EmailField(unique=True)
    full_name = models.CharField(max_length=150)
    # No default: every account must be given a role on purpose.
    role = models.CharField(max_length=20, choices=Role.choices)
    # Turn off to block sign-in without deleting the account or its history.
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['full_name']

    def __str__(self):
        return f'{self.full_name} ({self.get_role_display()})'

    @property
    def is_staff_member(self):
        return self.role != Role.CLIENT

    # A Profile is used as DRF's request.user once its token is checked
    # (see accounts/authentication.py), so it answers like a signed-in user.
    is_authenticated = True
    is_anonymous = False
