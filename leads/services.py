"""What happens when someone acts on a lead: the change itself, its line in
the activity history, and any task or notification it creates."""
from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounts.models import Profile, Role
from work.models import Notification, Task

from .models import Lead, LeadEvent, phone_key


class DuplicateLead(Exception):
    def __init__(self, existing):
        super().__init__(f'Duplicate of {existing.lead_id}')
        self.existing = existing


def find_duplicate(phone, email, exclude=None, alt_phone='', alt_email=''):
    """A lead that already has any of these numbers (last 10 digits) or emails, as its main or its alternate one."""
    leads = Lead.objects.all()
    if exclude is not None:
        leads = leads.exclude(pk=exclude.pk)
    keys = {k for k in (phone_key(phone), phone_key(alt_phone)) if k}
    emails = {e for e in ((email or '').strip().lower(), (alt_email or '').strip().lower()) if e}
    match = Q()
    if keys:
        match |= Q(phone_key__in=keys) | Q(alt_phone_key__in=keys)
    if emails:
        match |= Q(email_key__in=emails) | Q(alt_email_key__in=emails)
    return leads.filter(match).first() if match else None


def _touch(lead):
    lead.last_touch_at = timezone.now()
    lead.save(update_fields=['last_touch_at'])


@transaction.atomic
def create_lead(by, data):
    """Add one lead. Raises DuplicateLead if the phone or email is already known."""
    dup = find_duplicate(data.get('phone'), data.get('email'), alt_phone=data.get('alt_phone', ''), alt_email=data.get('alt_email', ''))
    if dup:
        raise DuplicateLead(dup)
    owner = data.pop('owner', None)
    lead = Lead.objects.create(created_by=by, **data)
    LeadEvent.objects.create(lead=lead, kind=LeadEvent.Kind.CREATED, by=by,
                             text=f'Lead added by {by.full_name} · source: {lead.source.name}')
    if owner:
        assign([lead], owner, by)
    return lead


BULK = 100  # from this many leads at once, assigning is done in a few big steps (the client gives 3,000 to 10,000 at a time)


def _assign_bulk(leads, agent, by):
    """The same as assign() for thousands of leads: a few queries instead of several per lead, and one task and one
    notification for the agent (and one per agent who lost leads) instead of thousands."""
    from collections import Counter
    now = timezone.now()
    moving = [l for l in leads if l.owner_id != agent.id]
    if not moving:
        return 0
    ids = [l.pk for l in moving]
    names = {}
    for l in moving:
        if l.owner_id:
            names[l.owner_id] = l.owner
    lost = Counter(l.owner_id for l in moving if l.owner_id and l.owner_id not in (by.pk, agent.pk))
    with transaction.atomic():
        Task.objects.filter(lead_id__in=ids, done=False).update(done=True, done_at=now)
        Lead.objects.filter(pk__in=ids, second_agent=agent).update(second_agent=None)
        Lead.objects.filter(pk__in=ids).update(owner=agent, last_touch_at=now)
        LeadEvent.objects.bulk_create([
            LeadEvent(lead_id=l.pk, kind=LeadEvent.Kind.ASSIGNED, by=by,
                      text=f'Assigned to {agent.full_name} by {by.full_name}' + (f' (was {names[l.owner_id].full_name})' if l.owner_id else ''))
            for l in moving], batch_size=1000)
        for owner_id, n in lost.items():
            Notification.objects.create(recipient=names[owner_id], text=f'{n} of your leads were moved to {agent.full_name} by {by.full_name}')
        Task.objects.create(title=f'First calls: {len(moving):,} new leads assigned to you', assignee=agent, due_at=now + timedelta(hours=24))
        Notification.objects.create(recipient=agent, text=f'{len(moving):,} new leads assigned to you by {by.full_name}', target='leads')
    return len(moving)


@transaction.atomic
def assign(leads, agent, by):
    """Give leads to an agent. The agent gets a first-call task and a notification."""
    if len(leads) >= BULK:
        return _assign_bulk(leads, agent, by)
    count = 0
    for lead in leads:
        if lead.owner_id == agent.id:
            continue
        previous = lead.owner
        # The old agent's open tasks for this lead are no longer theirs.
        Task.objects.filter(lead=lead, done=False).update(done=True, done_at=timezone.now())
        lead.owner = agent
        if lead.second_agent_id == agent.id:
            lead.second_agent = None  # the helper became the main agent
        lead.last_touch_at = timezone.now()
        lead.save(update_fields=['owner', 'second_agent', 'last_touch_at'])
        LeadEvent.objects.create(lead=lead, kind=LeadEvent.Kind.ASSIGNED, by=by,
                                 text=f'Assigned to {agent.full_name} by {by.full_name}' + (f' (was {previous.full_name})' if previous else ''))
        if previous and previous.pk not in (by.pk, agent.pk):  # the agent who had it is told it moved
            Notification.objects.create(recipient=previous, text=f'{lead.name} was moved to {agent.full_name} by {by.full_name}', lead=lead)
        Task.objects.create(title=f'First call: {lead.name}', assignee=agent, lead=lead,
                            due_at=timezone.now() + timedelta(hours=2))
        Notification.objects.create(recipient=agent, text=f'New lead assigned: {lead.name}', lead=lead)
        count += 1
    return count


@transaction.atomic
def update_details(lead, by, data):
    dup = find_duplicate(data.get('phone', lead.phone), data.get('email', lead.email), exclude=lead,
                         alt_phone=data.get('alt_phone', lead.alt_phone), alt_email=data.get('alt_email', lead.alt_email))
    if dup:
        raise DuplicateLead(dup)
    for field, value in data.items():
        setattr(lead, field, value)
    lead.last_touch_at = timezone.now()
    lead.save()
    LeadEvent.objects.create(lead=lead, kind=LeadEvent.Kind.EDITED, by=by, text='Details updated')
    return lead


@transaction.atomic
def set_alt_contact(lead, by, alt_phone, alt_email):
    """Add, change or remove (empty) the alternate number and email. Raises DuplicateLead if another lead already has one of them."""
    dup = find_duplicate(lead.phone, lead.email, exclude=lead, alt_phone=alt_phone, alt_email=alt_email)
    if dup:
        raise DuplicateLead(dup)
    lead.alt_phone, lead.alt_email = alt_phone, alt_email
    lead.last_touch_at = timezone.now()
    lead.save(update_fields=['alt_phone', 'alt_phone_key', 'alt_email', 'alt_email_key', 'last_touch_at'])
    text = f'Alternate contact {"updated" if (alt_phone or alt_email) else "removed"} by {by.full_name}'
    LeadEvent.objects.create(lead=lead, kind=LeadEvent.Kind.EDITED, by=by, text=text)
    case = getattr(lead, 'case', None)
    if case:
        from cases.models import CaseEvent
        CaseEvent.objects.create(case=case, kind='case', text=text, by=by, at=timezone.now())
    return lead


@transaction.atomic
def set_status(lead, by, status, callback_at=None, note=''):
    lead.status = status
    lead.callback_at = callback_at if status == 'callback' else None
    lead.last_touch_at = timezone.now()
    lead.save(update_fields=['status', 'callback_at', 'last_touch_at'])
    label = lead.get_status_display()
    # Call-back times are stored in UTC; the screen shows them in the lead's own time zone.
    when = f' · {callback_at:%b %d, %H:%M} UTC' if lead.callback_at else ''
    LeadEvent.objects.create(lead=lead, kind=LeadEvent.Kind.STATUS, by=by,
                             text=f'Status set to {label}{when}' + (f' · {note}' if note else ''))
    # Talking to the lead completes its first-call task.
    Task.objects.filter(lead=lead, assignee=by, done=False, title__startswith='First call:').update(
        done=True, done_at=timezone.now())
    return lead


@transaction.atomic
def set_second_agent(lead, by, agent):
    lead.second_agent = agent
    lead.save(update_fields=['second_agent'])
    text = f'Second agent set to {agent.full_name}' if agent else 'Second agent removed'
    LeadEvent.objects.create(lead=lead, kind=LeadEvent.Kind.ASSIGNED, by=by, text=f'{text} by {by.full_name}')


@transaction.atomic
def change_lead_id(lead, by, new_id):
    old = lead.lead_id
    lead.lead_id = new_id
    lead.save(update_fields=['lead_id'])
    LeadEvent.objects.create(lead=lead, kind=LeadEvent.Kind.ID_CHANGED, by=by,
                             text=f'Lead ID changed from {old} to {new_id} by {by.full_name}')


def _role_label(profile):
    return Role(profile.role).label


@transaction.atomic
def add_remark(lead, by, text):
    LeadEvent.objects.create(lead=lead, kind=LeadEvent.Kind.REMARK, by=by, text=text)
    _touch(lead)


@transaction.atomic
def notify_agent(lead, by, text):
    """Tell the assigned agent something: a remark, a follow-up task and a bell notification."""
    LeadEvent.objects.create(lead=lead, kind=LeadEvent.Kind.NOTIFY, by=by, text=text)
    _touch(lead)
    if lead.owner:
        Task.objects.create(title=f'Follow up on {lead.name} · from {_role_label(by)}', assignee=lead.owner,
                            lead=lead, due_at=timezone.now() + timedelta(hours=4))
        Notification.objects.create(recipient=lead.owner, lead=lead,
                                    text=f'{by.full_name} ({_role_label(by)}) on {lead.name}: {text}'[:300])


def agents():
    """Active agents leads can be assigned to."""
    # Invited agents can be given leads before their first sign-in, like the prototype.
    return Profile.objects.filter(role=Role.CALLER).exclude(status=Profile.Status.DEACTIVATED)
