"""A return cannot be filed without the client's SSN (or ITIN). This is the one rule for "finish filing work" and "mark filed":
no SSN on file blocks both, unless the Owner overrides it with a written reason (kept in the audit log).

Only whether a number exists is checked. The number itself is never read here."""
from rest_framework.exceptions import ValidationError

from accounts.models import Role
from audit import core as audit


def ssn_on_file(lead):
    details = getattr(lead, 'protected', None)
    return bool(details and details.ssn_last4)


def require_ssn(request, case, by, step):
    """Raise a clear error when the client has no SSN on file. The Owner can pass `ssn_override` (a reason of at least 5 characters). The flags in the error are the words yes and no, because the API turns every error value into text."""
    if ssn_on_file(case.lead):
        return
    reason = str((getattr(request, 'data', None) or {}).get('ssn_override') or '').strip()
    if by.role == Role.OWNER and len(reason) >= 5:
        audit.record(request, 'ssn.override', f'Owner went ahead without an SSN on file ({step}): {reason[:200]}', f'{case.case_id} · {case.lead.name}', result='alert')
        return
    who = 'You can override this with a reason.' if by.role == Role.OWNER else 'Ask the Owner to add the SSN or to override this.'
    raise ValidationError({'detail': f'No SSN is on file for {case.lead.name}, so this cannot be done yet. Add it on the lead page under Protected details. {who}',
                           'ssn_missing': 'yes', 'can_override': 'yes' if by.role == Role.OWNER else 'no'})
