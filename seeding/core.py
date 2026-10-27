"""Sample data for the real database.

Every row made here is marked as demo data by a fake address ending in
@demo.taxpolis.test, so `seed_demo --wipe` can remove exactly these rows and
never touches anything real. Each phase of the backend adds its own section.
"""
import random
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from accounts.models import Profile, Role
from leads.models import Lead, LeadEvent, LeadSource, Status, Visa, US_STATES
from work.models import Notification, Task

DEMO_DOMAIN = 'demo.taxpolis.test'

STAFF = [
    ('Anita K.', Role.CALLER), ('Rahul M.', Role.CALLER), ('Priya S.', Role.CALLER), ('Vikram D.', Role.CALLER),
    ('Nandini P.', Role.PROCESS), ('Kiran B.', Role.BILLING), ('Farah S.', Role.SUPPORT),
    ('Meera Rao', Role.CPA), ('Suresh Iyer', Role.CPA), ('Sana R.', Role.COMPLIANCE), ('Asha T.', Role.HR),
]
NAMES = [
    'Aarav Mehta', 'Sneha Iyer', 'Karthik Rao', 'Divya Nair', 'Rohit Sharma', 'Ananya Reddy', 'Vivek Gupta', 'Meera Pillai',
    'Siddharth Jain', 'Pooja Desai', 'Arjun Menon', 'Kavya Hegde', 'Nikhil Patel', 'Shruti Kulkarni', 'Manish Verma',
    'Lakshmi Narayan', 'Tarun Shetty', 'Nisha Bhat', 'Harsh Agarwal', 'Rekha Joshi', 'Sameer Khan', 'Deepa Krishnan',
    'Varun Malhotra', 'Ishita Banerjee', 'Aditya Rao', 'Pallavi Singh', 'Gaurav Kapoor', 'Swati Nambiar', 'Mohan Das', 'Jyoti Shah',
]
STATES = ['California', 'Texas', 'New Jersey', 'Illinois', 'Washington', 'Massachusetts', 'Georgia', 'Florida', 'Virginia',
          'Arizona', 'Michigan', 'North Carolina', 'New York']
NOTES = ['Wants to file with FBAR for India accounts.', 'Moved states mid-year; two W-2s.', 'Has rental income in India.',
         'Asked for a callback after 6 PM.', 'Referred by a friend. Filing jointly.', 'First year in the US.', '']
STATUS_MIX = ([Status.NEW] * 30 + [Status.NO_ANSWER] * 15 + [Status.CALLBACK] * 10 + [Status.INTERESTED] * 15
              + [Status.NOT_INTERESTED] * 8 + [Status.WRONG] * 3 + [Status.DNC] * 4)


def is_demo_email(email):
    return (email or '').lower().endswith('@' + DEMO_DOMAIN)


def has_demo_data():
    return Profile.objects.filter(email__iendswith='@' + DEMO_DOMAIN).exists() or Lead.objects.filter(email_key__endswith='@' + DEMO_DOMAIN).exists()


@transaction.atomic
def wipe():
    """Remove only the demo rows. Leads go first (their events, tasks and notifications go with them)."""
    leads = Lead.objects.filter(email_key__endswith='@' + DEMO_DOMAIN).delete()[0]
    people = Profile.objects.filter(email__iendswith='@' + DEMO_DOMAIN).delete()[0]
    return {'rows removed (leads and what hangs off them)': leads, 'rows removed (demo staff and what hangs off them)': people}


def _staff():
    out = []
    for i, (name, role) in enumerate(STAFF):
        email = f'{name.lower().replace(" ", ".").replace("..", ".").rstrip(".")}@{DEMO_DOMAIN}'
        out.append(Profile.objects.create(email=email, full_name=name, role=role, status=Profile.Status.ACTIVE))
    return out


@transaction.atomic
def seed(lead_count=120):
    rng = random.Random(42)
    now = timezone.now()
    staff = _staff()
    demo_agents = [p for p in staff if p.role == Role.CALLER]
    real = list(Profile.objects.exclude(email__iendswith='@' + DEMO_DOMAIN).filter(status__in=['active', 'invited']))
    real_agents = [p for p in real if p.role == Role.CALLER]
    owner = next((p for p in real if p.role == Role.OWNER), None)
    sources = list(LeadSource.objects.filter(prefix__in=['MT', 'REF', 'WEB', 'GA', 'HUB', 'LI']))
    weights = [8, 3, 3, 2, 2, 1]
    visas = [v for v, _ in Visa.choices]

    # The agents who get leads: the demo agents, plus every real agent so a real sign-in has something to work.
    agents = demo_agents + real_agents
    created = []
    for n in range(lead_count):
        name = NAMES[n % len(NAMES)] + ('' if n < len(NAMES) else f' {chr(65 + n // len(NAMES))}.')
        status = rng.choice(STATUS_MIX)
        unassigned = rng.random() < 0.08
        owner_agent = None if unassigned else (real_agents[n % len(real_agents)] if real_agents and n % 10 == 0 else rng.choice(demo_agents))
        age_days = rng.random() * 28
        when = now - timedelta(days=age_days)
        lead = Lead.objects.create(
            name=name, email=f'{name.lower().replace(" ", ".").replace("..", ".").rstrip(".")}{n}@{DEMO_DOMAIN}',
            phone=f'408555{100 + n:04d}'[-10:], visa=rng.choice(visas), state=rng.choice(STATES),
            source=rng.choices(sources, weights)[0], owner=owner_agent, status=status,
            callback_at=(now + timedelta(hours=rng.choice([-5, -2, 1, 6, 26]))) if status == Status.CALLBACK else None,
            consent_call=status != Status.DNC, consent_whatsapp=rng.random() > 0.15, notes=rng.choice(NOTES),
            created_by=owner or (agents[0] if agents else None),
        )
        touched = when + timedelta(hours=rng.random() * 40) if status != Status.NEW else when
        Lead.objects.filter(pk=lead.pk).update(created_at=when, last_touch_at=min(touched, now))
        LeadEvent.objects.create(lead=lead, kind=LeadEvent.Kind.CREATED, text='Lead created (sample data)', by=owner)
        if owner_agent:
            LeadEvent.objects.create(lead=lead, kind=LeadEvent.Kind.ASSIGNED, text=f'Assigned to {owner_agent.full_name}', by=owner)
        if status != Status.NEW:
            LeadEvent.objects.create(lead=lead, kind=LeadEvent.Kind.STATUS, text=f'Status set to {Status(status).label}', by=owner_agent)
        LeadEvent.objects.filter(lead=lead).update(at=when + timedelta(minutes=5))
        if owner_agent and status == Status.NEW:
            Task.objects.create(title=f'First call: {lead.name}', assignee=owner_agent, due_at=when + timedelta(days=1), lead=lead)
        created.append(lead)

    # A few notifications for the real people, so the bell and My work show something.
    notified = 0
    for person in [p for p in real if p.role in (Role.OWNER, Role.CALLER)]:
        mine = [l for l in created if l.owner_id == person.id] or created[:3]
        for lead in mine[:4]:
            Notification.objects.create(recipient=person, text=f'New lead assigned: {lead.name} (sample data)', lead=lead)
            notified += 1
    return {'staff': len(staff), 'leads': len(created), 'tasks': Task.objects.filter(lead__email_key__endswith='@' + DEMO_DOMAIN).count(),
            'notifications': notified, 'leads given to real agents': sum(1 for l in created if l.owner_id in {p.id for p in real_agents})}
