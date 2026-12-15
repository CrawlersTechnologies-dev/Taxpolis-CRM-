"""Handing a person's open work to someone else before they are moved to another team or switched off.

Open leads, open cases and open tasks never stay with a person who can no longer work them. The Owner chooses where they go:
one person of the same team, split evenly among that team, or the unassigned pool (the Owner assigns them later).
"""
from django.db import transaction
from django.db.models import Count, Q

from accounts.models import Profile, Role
from audit import core as audit
from cases.models import Case, CaseEvent
from leads.models import Lead, LeadEvent
from work.models import Notification, Task

LOST = ('client', 'dnc', 'not_interested', 'wrong')


def _leads(p):
    return Lead.objects.filter(owner=p).exclude(status__in=LOST)


def _cases(p):
    return Case.objects.exclude(status='closed').filter(Q(agent=p) | Q(review_cpa=p) | Q(exec_cpa=p))


def _tasks(p):
    return Task.objects.filter(assignee=p, done=False)


def holding(p):
    return {'leads': _leads(p).count(), 'cases': _cases(p).count(), 'tasks': _tasks(p).count()}


def total(p):
    return sum(holding(p).values())


def targets(p):
    """Who can take over: other people of the same team who can still sign in."""
    return Profile.objects.filter(role=p.role).exclude(pk=p.pk).exclude(status=Profile.Status.DEACTIVATED).order_by('full_name')


def check(p, data):
    """The chosen hand-over as (mode, people) or an error message. data = {'mode': 'one'|'split'|'pool', 'to': id}."""
    data = data if isinstance(data, dict) else {}
    mode, pool = data.get('mode'), list(targets(p))
    if mode == 'pool':
        return ('pool', []), None
    if mode == 'one':
        who = next((t for t in pool if str(t.pk) == str(data.get('to'))), None)
        return (('one', [who]), None) if who else (None, 'Choose who takes over their work.')
    if mode == 'split':
        return (('split', pool), None) if pool else (None, 'There is nobody else on this team to share it with.')
    return None, 'Choose where their leads, cases and tasks go.'


def _pick(people, load):
    """The person with the least so far, so a split stays even."""
    best = min(people, key=lambda t: load[t.pk])
    load[best.pk] += 1
    return best


@transaction.atomic
def hand_over(p, choice, by, request):
    mode, people = choice
    team = Profile.objects.values_list('role', flat=True).get(pk=p.pk)  # their team as saved, not the one they are moving to
    load = {t.pk: 0 for t in people}
    if mode == 'split':  # start from what each already holds
        for t in people:
            load[t.pk] = Lead.objects.filter(owner=t).exclude(status__in=LOST).count()
    got = {t.pk: {'leads': 0, 'cases': 0, 'tasks': 0} for t in people}
    pool = mode == 'pool'
    where = 'the unassigned pool' if pool else people[0].full_name if mode == 'one' else 'the team (split evenly)'

    for lead in _leads(p).order_by('id'):
        new = None if pool else (people[0] if mode == 'one' else _pick(people, load))
        lead.owner = new
        lead.save(update_fields=['owner'])
        LeadEvent.objects.create(lead=lead, kind=LeadEvent.Kind.ASSIGNED, by=by,
                                 text=f'Handed over from {p.full_name} to {new.full_name if new else "the unassigned pool"} by {by.full_name}')
        if new:
            got[new.pk]['leads'] += 1
    Lead.objects.filter(second_agent=p).update(second_agent=None)

    for case in _cases(p).order_by('id'):
        new = None if pool else (people[0] if mode == 'one' else _pick(people, load))
        for field in ('agent', 'review_cpa', 'exec_cpa'):
            if getattr(case, field + '_id') == p.pk:
                setattr(case, field, new)
        case.save(update_fields=['agent', 'review_cpa', 'exec_cpa'])
        CaseEvent.objects.create(case=case, kind='agent', by=by, text=f'Handed over from {p.full_name} to {new.full_name if new else "the unassigned pool"} by {by.full_name}')
        if new:
            got[new.pk]['cases'] += 1

    for task in _tasks(p).order_by('id'):
        new = None if pool else (people[0] if mode == 'one' else _pick(people, load))
        task.assignee = new
        if new is None:
            task.role = task.role or team  # stays visible to the whole team until someone takes it
        task.save(update_fields=['assignee', 'role'])
        if new:
            got[new.pk]['tasks'] += 1

    for t in people:
        g = got[t.pk]
        if any(g.values()):
            Notification.objects.create(recipient=t, text=f'{p.full_name}’s work was handed to you: {g["leads"]} leads, {g["cases"]} open cases, {g["tasks"]} tasks.')
    audit.record(request, 'staff.handover', f'Handed over {p.full_name}’s open work to {where}', p.email)
    return where
