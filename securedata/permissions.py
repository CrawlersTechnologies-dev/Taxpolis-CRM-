from accounts.models import Role
from cases.models import Case
from cases.permissions import visible_cases_queryset
from leads.models import Lead
from leads.permissions import visible_leads

# Who may enter and reveal full SSN and bank details. Everyone who can see the
# lead or case sees them masked. This list is replaced by the Roles screen's
# "See full SSN and bank details" switch in step 1.3.
FULL_ACCESS_ROLES = (Role.OWNER, Role.PROCESS, Role.CPA)


def can_use_full_details(profile):
    return profile.role in FULL_ACCESS_ROLES


def lead_for(profile, lead_id):
    """The lead, if this person may see it directly or through one of their cases; else None."""
    lead = Lead.objects.filter(lead_id=lead_id.upper()).first()
    if not lead:
        return None
    if visible_leads(profile, Lead.objects.filter(pk=lead.pk)).exists():
        return lead
    if visible_cases_queryset(profile, Case.objects.filter(lead=lead)).exists():
        return lead
    return None
