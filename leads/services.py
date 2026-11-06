"""What happens when someone acts on a lead: the change itself, its line in
the activity history, and any task or notification it creates."""
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from accounts.models import Profile, Role
from work.models import Notification, Task

from .models import Lead, LeadEvent, phone_key


class DuplicateLead(Exception):
    def __init__(self, existing):
        super().__init__(f'Duplicate of {existing.lead_id}')
        self.existing = existing


def find_duplicate(phone, email, exclude=None):
    """A lead with the same phone (last 10 digits) or email, if any."""
    leads = Lead.objects.all()
    if exclude is not None:
        leads = leads.exclude(pk=exclude.pk)
    key = phone_key(phone)
    if key:
        dup = leads.filter(phone_key=key).first()
        if dup:
            return dup
    email = (email or '').strip().lower()
    if email:
        return leads.filter(email_key=email).first()
    return None


def _touch(lead):
    lead.last_touch_at = timezone.now()
    lead.save(update_fields=['last_touch_at'])


@transaction.atomic
def create_lead(by, data):
    """Add one lead. Raises DuplicateLead if the phone or email is already known."""
    dup = find_duplicate(data.get('phone'), data.get('email'))
    if dup:
        raise DuplicateLead(dup)
    owner = data.pop('owner', None)
    lead = Lead.objects.create(created_by=by, **data)
    LeadEvent.objects.create(lead=lead, kind=LeadEvent.Kind.CREATED, by=by,
                             text=f'Lead added by {by.full_name} · source: {lead.source.name}')
    if owner:
        assign([lead], owner, by)
    return lead


@transaction.atomic
def assign(leads, agent, by):
    """Give leads to an agent. The agent gets a first-call task and a notification."""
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
    dup = find_duplicate(data.get('phone', lead.phone), data.get('email', lead.email), exclude=lead)
    if dup:
        raise DuplicateLead(dup)
    for field, value in data.items():
        setattr(lead, field, value)
    lead.last_touch_at = timezone.now()
    lead.save()
    LeadEvent.objects.create(lead=lead, kind=LeadEvent.Kind.EDITED, by=by, text='Details updated')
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
