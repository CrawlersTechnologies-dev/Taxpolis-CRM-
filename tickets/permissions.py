"""Who may see and work on tickets.

Working on tickets (reply, assign, close) is the Support module: whoever has the "Support" switch on
the Roles & permissions screen (shipped on for Support and the Owner). Compliance can read every
ticket but change nothing. Anyone else on staff can raise a ticket and sees only the ones they raised.
"""
from accounts.models import Role
from accounts.roleperms import has

from .models import Ticket


def can_work(profile):
    return has(profile, 'mod.support')


def can_raise(profile):
    return profile.role not in (Role.COMPLIANCE, Role.HR, Role.CLIENT)


def visible_tickets(profile, queryset):
    if can_work(profile) or profile.role == Role.COMPLIANCE:
        return queryset
    if can_raise(profile):
        return queryset.filter(raised_by=profile)
    return queryset.none()


def source_for(profile):
    return {Role.CALLER: Ticket.Source.AGENT, Role.BILLING: Ticket.Source.BILLING,
            Role.CPA: Ticket.Source.CPA}.get(profile.role, Ticket.Source.TEAM)
