"""In-house tickets: a request from one team to another about a client. Raise, assign, reply, resolve, remind, reopen, and escalate when late."""
from datetime import timedelta

from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from accounts.models import Profile, Role
from audit import core as audit
from cases.models import CaseEvent
from securedata.scan import sensitive_kind
from visibility import rules
from work.models import Notification, Task

from .models import CATEGORIES, DUE_HOURS, PRIORITIES, TEAMS, InhouseMessage, InhouseTicket

STAFF = (Role.OWNER, Role.CALLER, Role.PROCESS, Role.CPA, Role.BILLING, Role.SUPPORT)
TEAM_LABEL = {'billing': 'Billing', 'process': 'Process', 'cpa': 'CPA', 'caller': 'Agent'}
REMIND_GAP = timedelta(hours=4)


VIEW = STAFF + (Role.COMPLIANCE, Role.HR)  # Compliance and HR can look (when the Owner lets them), not raise


def can_raise(profile):
    return profile.role in STAFF


def is_worker(profile, t):
    """Who works a ticket: the Owner, and people on the team it was sent to (for the agent team: only the agent on the file)."""
    if profile.role == Role.OWNER:
        return True
    if t.team == 'caller':
        return profile.role == Role.CALLER and t.owner_id == profile.pk
    return profile.role == t.team


def visible(profile, qs=None):
    qs = qs if qs is not None else InhouseTicket.objects.all()
    mode = rules.inhouse_mode(profile)
    if profile.role == Role.OWNER or mode == 'all':
        return qs
    mine = Q(raised_by=profile) | Q(owner=profile)
    team_q = Q(team=profile.role) if profile.role in TEAMS and profile.role != Role.CALLER else Q(pk__in=[])
    if mode == 'team':
        return qs.filter(mine | team_q)
    return qs.filter(mine | (team_q & Q(owner__isnull=True)))  # 'mine': also what was sent to my team and nobody has picked up yet


def _check_text(text, what):
    kind = sensitive_kind(text or '')
    if kind:
        raise ValidationError(f'{what} seems to contain a {kind}. Remove it: SSNs and account numbers never go in tickets.')


def _team_people(team, owner=None):
    if team == 'caller':
        return [owner] if owner else []
    return list(Profile.objects.filter(role=team, status=Profile.Status.ACTIVE))


def _tell(people, text, lead, skip=None, news=False):
    """news=True: an update on a ticket (resolved, reopened, a reply) that also counts on the In-house tickets item until seen.
    New and assigned tickets are counted there anyway, as tickets to work."""
    told = {p for p in people if p and p != skip}
    for p in told:
        Notification.objects.create(recipient=p, text=text[:300], lead=lead, target='inhouse' if news else '')
    return told


def _tell_owners(text, lead, skip=None, told=()):
    """The Owner (Admin) hears about every new ticket and every reply, in every team: the client's decision (8 Dec 2026).
    Someone already told about it, or who did it, is not told twice."""
    owners = Profile.objects.filter(role=Role.OWNER, status=Profile.Status.ACTIVE)
    _tell([o for o in owners if o not in told], text, lead, skip=skip)


def _case_note(t, text, by):
    if t.case_id:
        CaseEvent.objects.create(case=t.case, kind='case', text=text, by=by, at=timezone.now())


def _name(t):
    return t.lead.name


def create(request, by, team, owner, case, lead, category, priority, body, source_ticket=None):
    if not can_raise(by):
        raise PermissionDenied('Your role can’t raise in-house tickets.')
    if team not in TEAMS:
        raise ValidationError('Choose the team this is for. Tickets for Support go in Tickets.')
    if team == by.role and by.role != Role.OWNER:
        raise ValidationError('Choose another team: this is for requests between teams.')
    if category not in CATEGORIES:
        raise ValidationError('Choose a category.')
    priority = priority or 'Normal'
    if priority not in PRIORITIES:
        raise ValidationError('Choose a priority.')
    body = (body or '').strip()
    if len(body) < 5:
        raise ValidationError('Describe the issue so the team can help.')
    _check_text(body, 'The message')
    if not lead:
        raise ValidationError('Choose the client this is about.')
    if team == 'caller':
        owner = (case.agent if case else None) or lead.owner
        if not owner:
            raise ValidationError('This client has no agent yet.')
    elif owner and (owner.role != team or not owner.can_sign_in):
        raise ValidationError('Pick someone in that team, or leave it for anyone.')
    now = timezone.now()
    t = InhouseTicket.objects.create(team=team, owner=owner, raised_by=by, raised_role=by.role, case=case, lead=lead, source_ticket=source_ticket, category=category, priority=priority,
                                     due_at=now + timedelta(hours=DUE_HOURS[priority]))
    InhouseMessage.objects.create(ticket=t, by=by, text=body)
    Task.objects.create(title=f'{t.ticket_id} · {category}: {lead.name} (from {by.get_role_display()})', role='' if owner else team, assignee=owner, lead=lead, due_at=t.due_at)
    who = _team_people(team, owner) if not owner else [owner]
    told = _tell(who, f'New in-house ticket {t.ticket_id} from {by.get_role_display()}: {category} · {lead.name}', lead, skip=by)
    _tell_owners(f'New in-house ticket {t.ticket_id} for {TEAM_LABEL[team]} from {by.full_name}: {category} · {lead.name}', lead, skip=by, told=told)
    _case_note(t, f'Ticket {t.ticket_id} raised for {TEAM_LABEL[team]} by {by.full_name} · {category}: {body[:200]}', by)
    audit.record(request, 'inhouse.create', f'Raised an in-house ticket for {TEAM_LABEL[team]}', f'{t.ticket_id} · {lead.name}')
    return t


def _task(t):
    return Task.objects.filter(lead=t.lead, title__startswith=t.ticket_id)


def update(request, t, by, owner_given, owner_id, status, note):
    worker, raiser = is_worker(by, t), t.raised_by_id == by.pk or by.role == Role.OWNER
    if not (worker or raiser):
        raise PermissionDenied('You can’t change this ticket.')
    note = (note or '').strip()
    _check_text(note, 'The note')
    now = timezone.now()
    changed = False
    if owner_given and worker and t.status != 'resolved' and t.team != 'caller':
        new = Profile.objects.filter(pk=owner_id, role=t.team, status=Profile.Status.ACTIVE).first() if owner_id else None
        if owner_id and not new:
            raise ValidationError('Pick someone in that team, or anyone.')
        if (new.pk if new else None) != t.owner_id:
            t.owner = new
            t.save(update_fields=['owner'])
            _task(t).update(assignee=new, role='' if new else t.team)
            InhouseMessage.objects.create(ticket=t, by=by, text='Assigned to ' + (new.full_name if new else 'anyone in the team'))
            if new:
                _tell([new], f'{t.ticket_id} was assigned to you by {by.full_name}: {t.category} · {_name(t)}', t.lead, skip=by)
            changed = True
    status = status or t.status
    if status not in ('open', 'working', 'resolved'):
        raise ValidationError('Pick a status.')
    if status != t.status:
        if status == 'resolved' and not worker:
            raise PermissionDenied('Only the team can resolve it.')
        if status in ('open', 'working') and t.status == 'resolved' and not (raiser or worker):
            raise PermissionDenied('Only the person who raised it can reopen it.')
        if status == 'working' and not worker:
            raise PermissionDenied('Only the team can start work.')
        if status == 'resolved' and not note:
            raise ValidationError('Add a note saying how it was resolved.')
        if note:
            InhouseMessage.objects.create(ticket=t, by=by, text=note)
        was = t.status
        t.status = status
        if status == 'resolved':
            t.closed_at, t.closed_by = now, by
            _task(t).update(done=True, done_at=now)
            _post_back(t, by, note)
        elif was == 'resolved':
            t.closed_at, t.closed_by, t.escalated_at = None, None, None
            _task(t).update(done=False, done_at=None)
        if status == 'working' and not t.owner and by.role == t.team:
            t.owner = by
        t.save()
        word = {'resolved': 'resolved', 'working': 'being worked on', 'open': 'reopened'}[status]
        told = _tell([t.raised_by] if worker else _team_people(t.team, t.owner), f'Ticket {t.ticket_id} ({_name(t)}) was {word} by {by.full_name}' if worker else f'{by.full_name} {word} ticket {t.ticket_id} ({_name(t)})', t.lead, skip=by, news=True)
        if note:  # a reply that also changes the status (a resolve always has one)
            _tell_owners(f'{t.ticket_id} ({TEAM_LABEL.get(t.team, t.team)} · {_name(t)}) was {word} by {by.full_name}: {note[:120]}', t.lead, skip=by, told=told)
        if status == 'open' and t.owner:
            _tell([t.owner], f'{t.ticket_id} was reopened by {by.full_name}', t.lead, skip=by)
        _case_note(t, f'Ticket {t.ticket_id} {word} by {by.full_name}' + (f' · {note[:200]}' if note else ''), by)
        changed = True
    elif note:
        InhouseMessage.objects.create(ticket=t, by=by, text=note)
        if worker:
            told = _tell([t.raised_by], f'{by.full_name} replied on your ticket {t.ticket_id} ({_name(t)})', t.lead, skip=by, news=True)
        else:
            told = _tell(_team_people(t.team, t.owner), f'{by.full_name} added a note on {t.ticket_id}', t.lead, skip=by, news=True)
        _tell_owners(f'{by.full_name} replied on {t.ticket_id} ({TEAM_LABEL.get(t.team, t.team)} · {_name(t)}): {note[:120]}', t.lead, skip=by, told=told)
        changed = True
    if not changed:
        raise ValidationError('Nothing changed. Add a note or change the status.')
    audit.record(request, 'inhouse.update', f'In-house ticket {t.status}', f'{t.ticket_id} · {_name(t)}')
    return t


def _post_back(t, by, note):
    """A client ticket that Support sent on to a team: the team's answer goes back into that ticket for Support to pass on."""
    src = t.source_ticket
    if src:
        from tickets.models import TicketMessage
        TicketMessage.objects.create(ticket=src, kind=TicketMessage.Kind.SYSTEM, by=by, text=f'Answer from {TEAM_LABEL.get(t.team, t.team)} ({by.full_name}) on {t.ticket_id}: {note}')
        if src.raised_by_id or src.owner_id:
            _tell([src.owner or src.raised_by], f'{TEAM_LABEL.get(t.team, t.team)} answered {t.ticket_id} for ticket {src.ticket_id}', t.lead, skip=by)


def remind(request, t, by):
    if t.status == 'resolved':
        raise ValidationError('This ticket is resolved.')
    if not (t.raised_by_id == by.pk or by.role == Role.OWNER):
        raise PermissionDenied('Only the person who raised it can send a reminder.')
    now = timezone.now()
    if t.last_reminder_at and now - t.last_reminder_at < REMIND_GAP:
        raise ValidationError('You sent a reminder a short while ago. Try again later.')
    t.last_reminder_at = now
    t.save(update_fields=['last_reminder_at'])
    InhouseMessage.objects.create(ticket=t, by=by, text='Reminder: still waiting for an answer.')
    _tell(_team_people(t.team, t.owner), f'Reminder from {by.full_name} on {t.ticket_id}: {t.category} · {_name(t)}', t.lead, skip=by)
    audit.record(request, 'inhouse.remind', 'Reminded the team about a ticket', f'{t.ticket_id} · {_name(t)}')


def escalate_overdue():
    """Tickets past their due time: the team and the Owner are told once."""
    now = timezone.now()
    late = InhouseTicket.objects.filter(due_at__lt=now, escalated_at__isnull=True).exclude(status='resolved').select_related('lead', 'owner')
    for t in late:
        InhouseTicket.objects.filter(pk=t.pk, escalated_at__isnull=True).update(escalated_at=now)
        owners = list(Profile.objects.filter(role=Role.OWNER, status=Profile.Status.ACTIVE))
        _tell(_team_people(t.team, t.owner) + owners, f'Overdue: {t.ticket_id} ({t.category} · {_name(t)}) for {TEAM_LABEL[t.team]} has passed its due time', t.lead)
