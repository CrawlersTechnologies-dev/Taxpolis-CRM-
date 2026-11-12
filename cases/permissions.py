from accounts.models import Role
from .models import Case, CaseStatus, STATUS_STAGE_OWNER


def visible_cases_queryset(profile, queryset):
    """Filter cases by role access, then by the Owner's closed-case rule."""
    from visibility import rules
    return rules.hide_closed(profile, _by_role(profile, queryset))


def _by_role(profile, queryset):
    if profile.role == Role.OWNER or profile.role in (Role.PROCESS, Role.BILLING, Role.SUPPORT, Role.COMPLIANCE):
        return queryset
    if profile.role == Role.CALLER:
        return queryset.filter(agent=profile)
    if profile.role == Role.CPA:
        return queryset.filter(models_Q_cpa(profile))
    return queryset.none()


def models_Q_cpa(profile):
    from django.db.models import Q
    # Also a file waiting for a quote that has no CPA at all (its CPA was removed): every CPA sees it and one of them can take it.
    return Q(review_cpa=profile) | Q(exec_cpa=profile) | Q(status=CaseStatus.CPA_REVIEW, review_cpa__isnull=True)


def can_edit_file_info(profile, case: Case):
    """File type and old file numbers: Owner, Process, or the CPA on this file (while it is not closed)."""
    if case.status == CaseStatus.CLOSED:
        return False
    if profile.role in (Role.OWNER, Role.PROCESS):
        return True
    return profile.role == Role.CPA and profile.id in (case.review_cpa_id, case.exec_cpa_id)


def can_fix_file_numbers(profile, case: Case):
    """Correct the current file number or edit the old ones. Same people as above, and the Owner even after the file is closed."""
    return profile.role == Role.OWNER or can_edit_file_info(profile, case)


def can_act_on_case(profile, case: Case):
    """Can this profile take an action at the current stage of this case?"""
    if profile.role == Role.OWNER:
        return True
    if profile.role == Role.COMPLIANCE:
        return False

    stage_owner = STATUS_STAGE_OWNER.get(case.status)
    if not stage_owner or stage_owner == 'client':
        # Stages where agent can act for client (e.g. document link or resubmission)
        if case.status in (CaseStatus.LINK_SHARED, CaseStatus.RESUBMISSION):
            return profile.role == Role.CALLER and case.agent_id == profile.id
        return False

    if stage_owner == 'agent':
        return profile.role == Role.CALLER and case.agent_id == profile.id
    if stage_owner == 'process':
        return profile.role == Role.PROCESS
    if stage_owner == 'cpa':
        if case.status == CaseStatus.CPA_REVIEW:
            return profile.role == Role.CPA and case.review_cpa_id == profile.id
        return profile.role == Role.CPA and case.exec_cpa_id == profile.id
    if stage_owner == 'billing':
        return profile.role == Role.BILLING
    if stage_owner == 'support':
        return profile.role == Role.SUPPORT

    return False
