from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from accounts.models import Profile, Role
from audit import core as audit
from cases.models import Case, CaseEvent
from securedata.scan import sensitive_kind
from work.models import Notification, Task

from .models import CATEGORIES, CHANNELS, PRIORITIES, RESOLVE_CHANNELS, Ticket, TicketMessage
from .permissions import can_raise, can_work, source_for

# Teams a ticket can be turned into a task for, and the role that picks the task up.
TASK_TEAMS = {'CPA': Role.CPA, 'Process': Role.PROCESS, 'Billing': Role.BILLING, 'Support': Role.SUPPORT, 'Agent': Role.CALLER}
OWNER_ROLES = (Role.OWNER, Role.SUPPORT, Role.BILLING, Role.PROCESS)


def about(ticket):
    return f'{ticket.ticket_id} · {ticket.lead.name}'


def _check_text(text, what):
    kind = sensitive_kind(text)
    if kind:
        raise ValidationError(f'{what} seems to contain a {kind}. Remove it: SSNs and account numbers never go in tickets.')


def _require_work(profile):
    if not can_work(profile):
        raise PermissionDenied('Only the Support team can do this.')


def create(request, by, lead, subject, body, channel, category, priority):
    if not can_raise(by):
        raise PermissionDenied('Your role can’t raise tickets.')
    subject, body = subject.strip(), (body or '').strip()
    if len(subject) < 3:
        raise ValidationError('Enter a subject.')
    for text, what in ((subject, 'The subject'), (body, 'The message')):
        _check_text(text, what)
    if channel not in CHANNELS:
        raise ValidationError('Choose a channel.')
    category = category or 'Other'
    if category not in CATEGORIES:
        raise ValidationError('Choose a category.')
    priority = priority or ('Urgent' if category == 'IRS notice' else 'Normal')
    if priority not in PRIORITIES:
        raise ValidationError('Choose a priority.')
    ticket = Ticket.objects.create(
        lead=lead, subject=subject, channel=channel, category=category, priority=priority,
        owner=by if can_work(by) else None, source=source_for(by), raised_by=by,
    )
    TicketMessage.objects.create(ticket=ticket, kind=TicketMessage.Kind.CLIENT, text=body or subject, at=ticket.created_at)
    audit.record(request, 'ticket.create', 'Raised a ticket', about(ticket))
    return ticket


def reply(request, ticket, by, text):
    _require_work(by)
    if ticket.status != Ticket.Status.OPEN:
        raise ValidationError('Reopen the ticket to reply.')
    text = (text or '').strip()
    if not text:
        raise ValidationError('Write a reply first.')
    _check_text(text, 'Your reply')
    TicketMessage.objects.create(ticket=ticket, kind=TicketMessage.Kind.AGENT, by=by, text=text)
    if not ticket.first_response_at:
        ticket.first_response_at = timezone.now()
        ticket.save(update_fields=['first_response_at'])
    audit.record(request, 'ticket.reply', 'Replied to a ticket', about(ticket))


def update(request, ticket, by, category=None, priority=None, owner_id=None, owner_given=False):
    _require_work(by)
    changes = []
    if category is not None and category != ticket.category:
        if category not in CATEGORIES:
            raise ValidationError('Choose a category.')
        changes.append(f'category: {ticket.category} → {category}')
        ticket.category = category
    if priority is not None and priority != ticket.priority:
        if priority not in PRIORITIES:
            raise ValidationError('Choose a priority.')
        changes.append(f'priority: {ticket.priority} → {priority}')
        ticket.priority = priority
    if owner_given:
        new = Profile.objects.filter(pk=owner_id, role__in=OWNER_ROLES).exclude(status=Profile.Status.DEACTIVATED).first() if owner_id else None
        if owner_id and not new:
            raise ValidationError('Choose someone on the Support, Billing, Process or Owner team.')
        if (new and new.pk) != ticket.owner_id:
            changes.append(f'owner: {ticket.owner.full_name if ticket.owner else "none"} → {new.full_name if new else "none"}')
            ticket.owner = new
    if changes:
        ticket.save()
        audit.record(request, 'ticket.update', 'Changed a ticket', f'{about(ticket)} · ' + '; '.join(changes))


def close(request, ticket, by):
    _require_work(by)
    if ticket.status == Ticket.Status.CLOSED:
        return
    ticket.status, ticket.closed_at, ticket.csat_sent = Ticket.Status.CLOSED, timezone.now(), True
    ticket.save()
    TicketMessage.objects.create(ticket=ticket, kind=TicketMessage.Kind.SYSTEM, by=by, text=f'Closed by {by.full_name}')
    audit.record(request, 'ticket.close', 'Closed a ticket', about(ticket))


@transaction.atomic
def resolve(request, ticket, by, channel, note):
    """Close a ticket with a note the client sees: saved as a reply, kept on the ticket, written to the case history,
    and the staff member who raised it is told."""
    _require_work(by)
    if ticket.status != Ticket.Status.OPEN:
        raise ValidationError('This ticket is already closed.')
    if channel not in RESOLVE_CHANNELS:
        raise ValidationError('Choose how you reached the client.')
    note = (note or '').strip()
    if len(note) < 5:
        raise ValidationError('Write what you did for the client.')
    if len(note) > 500:
        raise ValidationError('Keep the resolution under 500 characters.')
    _check_text(note, 'The resolution')
    now = timezone.now()
    TicketMessage.objects.create(ticket=ticket, kind=TicketMessage.Kind.AGENT, by=by, text=note, at=now)
    ticket.resolution, ticket.resolution_channel, ticket.resolved_by = note, channel, by
    if not ticket.first_response_at:
        ticket.first_response_at = now
    ticket.save()
    close(request, ticket, by)
    case = Case.objects.filter(lead=ticket.lead).first()
    if case:
        CaseEvent.objects.create(case=case, kind='support', by=by, text=f'Ticket {ticket.ticket_id} resolved by {by.full_name} · {channel}: {note}')
    if ticket.raised_by and ticket.raised_by != by and ticket.raised_by.role != Role.CLIENT:
        Notification.objects.create(recipient=ticket.raised_by, lead=ticket.lead,
                                    text=f'Your ticket {ticket.ticket_id} ({ticket.lead.name}) was resolved by {by.full_name}'[:300])
    audit.record(request, 'ticket.resolve', f'Resolved a ticket with a note ({channel})', about(ticket))


def reopen(request, ticket, by):
    _require_work(by)
    if ticket.status == Ticket.Status.OPEN:
        return
    ticket.status, ticket.closed_at = Ticket.Status.OPEN, None
    ticket.resolution, ticket.resolution_channel, ticket.resolved_by = '', '', None
    ticket.save()
    TicketMessage.objects.create(ticket=ticket, kind=TicketMessage.Kind.SYSTEM, by=by, text=f'Reopened by {by.full_name}')
    audit.record(request, 'ticket.reopen', 'Reopened a ticket', about(ticket))


def convert_to_task(request, ticket, by, team):
    _require_work(by)
    if team not in TASK_TEAMS:
        raise ValidationError('Choose ' + ', '.join(TASK_TEAMS) + '.')
    role = TASK_TEAMS[team]
    case = Case.objects.filter(lead=ticket.lead).first()
    # An Agent task goes to the client's own agent (the case's, else the lead's); any other team gets it as a team task.
    owner = None
    if role == Role.CALLER:
        owner = (case.agent if case and case.agent_id else None) or ticket.lead.owner
    Task.objects.create(title=f'{ticket.ticket_id}: {ticket.subject}', role=role, assignee=owner, lead=ticket.lead)
    TicketMessage.objects.create(ticket=ticket, kind=TicketMessage.Kind.SYSTEM, by=by, text=f'Converted to {team} action item by {by.full_name}')
    # Tell the person (or everyone in that team) in the bell, so the task is not missed on My work. It opens the client's case when there is one.
    target = f'case/{case.case_id}' if case else ''
    people = [owner] if owner else Profile.objects.filter(role=role, status=Profile.Status.ACTIVE)
    for person in people:
        if person.pk != by.pk:
            Notification.objects.create(recipient=person, lead=ticket.lead, target=target,
                                        text=f'New task from {by.full_name}: {ticket.ticket_id} {ticket.subject} ({ticket.lead.name})'[:300])
    audit.record(request, 'ticket.task', 'Turned a ticket into a task', f'{about(ticket)} → {team}')
