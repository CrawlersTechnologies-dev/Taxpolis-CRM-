from accounts.roleperms import has
from cases.models import Case
from cases.permissions import visible_cases_queryset
from leads.models import Lead
from leads.permissions import visible_leads

def can_use_full_details(profile):
    """May enter and reveal full SSN and bank details: the Roles screen's "See full SSN and bank
    details" switch (shipped on for Owner, Process and CPA). Everyone else who can see the lead
    or case sees them masked."""
    return has(profile, 'data.ssn')


def can_edit_details(profile):
    """May enter, replace or remove SSN and bank details: the "Add or change" switch, separate from seeing them in full
    (shipped on for Owner, Process, CPA and Billing; Billing still sees only the last 4 digits)."""
    return has(profile, 'data.ssnEdit')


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
