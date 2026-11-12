"""Numbers for the Owner screens, worked out live from the other apps. Nothing is stored here.

Revenue is money actually received (payments recorded by Billing or paid by card), counted on the day it was received.
"""
import os
from datetime import timedelta

from django.db.models import Count, Q
from django.utils import timezone

from audit.models import AuditEntry
from billing.models import Invoice, Payment
from cases.models import Case, CaseReview, CaseStatus
from compliance import review as comp_review, scan, watch
from leads.models import Lead, LeadCall, LeadEvent
from tickets.models import Ticket

DAY = timedelta(days=1)
HOUR = timedelta(hours=1)
# Days in one stage before a case counts as overdue (the prototype's LATE_DAYS).
LATE_DAYS = {'link_shared': 3, 'resubmission': 2, 'returned': 1, 'submitted': 1, 'cpa_review': 2, 'billing': 1, 'invoiced': 7,
             'paid': 1, 'in_progress': 3, 'esign': 3, 'verified': 2, 'filed': 2}
STEP_LABEL = {s.value: s.label for s in CaseStatus}


def open_cases():
    return Case.objects.exclude(status=CaseStatus.CLOSED).select_related('lead')


def overdue(cases, now):
    return [c for c in cases if now - c.status_since > timedelta(days=LATE_DAYS.get(c.status, 99))]


def ago(t, now):
    d = now - t
    return f'{max(1, int(d.total_seconds() // 60))}m' if d < HOUR else f'{int(d.total_seconds() // 3600)}h' if d < DAY else f'{d.days}d'


def money(v):
    return float(v)


def revenue(now):
    """What has come in, what is still owed, and the last eight weeks of money received (weeks start on Monday)."""
    local = timezone.localtime(now)
    month_start = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    week_start = (local - timedelta(days=local.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    weeks = [week_start - timedelta(weeks=i) for i in range(7, -1, -1)]
    payments = list(Payment.objects.filter(at__gte=weeks[0]).values_list('amount', 'at'))
    chart = [{'label': w.strftime('%b ') + str(w.day),
              'amount': money(sum(a for a, t in payments if w <= timezone.localtime(t) < w + timedelta(weeks=1)))} for w in weeks]
    unpaid = [i for i in Invoice.objects.filter(case__status=CaseStatus.INVOICED).select_related('case').prefetch_related('payments')]
    week_total = lambda start: sum(a for a, t in payments if timezone.localtime(t) >= start)
    return {
        'month': money(sum(Payment.objects.filter(at__gte=month_start).values_list('amount', flat=True))),
        'week': money(week_total(week_start)),
        'total': money(sum(Payment.objects.values_list('amount', flat=True))),
        'outstanding': money(sum(i.balance for i in unpaid)), 'outstanding_count': len(unpaid),
        'overdue': sum(1 for i in unpaid if now - i.shared_at > timedelta(days=LATE_DAYS['invoiced'])),
        'discounts': money(sum(Invoice.objects.values_list('discount', flat=True))),
        'to_confirm': Case.objects.filter(status=CaseStatus.PAID).count(),
        'chart': chart,
    }


def exceptions(now):
    """Things the Owner should look at: colour, title, detail, where to go."""
    out = []
    unassigned = Lead.objects.filter(owner__isnull=True).exclude(status__in=watch.DONE).count()
    if unassigned:
        out.append(('amber', f'{unassigned} unassigned leads', 'Assign them to agents', 'leads'))
    active = Lead.objects.filter(case__isnull=True).exclude(status__in=watch.DONE)
    for l in active.filter(watch.group_filters(now)['untouched']).select_related('owner')[:20]:
        out.append(('amber', f'Untouched lead: {l.name}', f'{l.owner.full_name} · {ago(l.last_touch_at, now)} ago', 'lead/' + l.lead_id))
    for c in overdue(open_cases(), now):
        late_red = c.status in ('invoiced', 'returned')
        out.append(('red' if late_red else 'amber', f'{c.lead.name}: {c.status.replace("_", " ")}', f'overdue · in this stage {ago(c.status_since, now)}', 'case/' + c.case_id))
    for t in Ticket.objects.filter(status='open').select_related('lead'):
        if t.sla_due - now < HOUR:
            out.append(('red', f'SLA {"breached" if t.sla_due < now else "risk"}: {t.ticket_id}', t.subject, 'ticket/' + t.ticket_id))
    flags = [i for i in comp_review.items(scan.rules()) if i['state'] == 'open']
    for i in flags[:10]:
        out.append(('amber', f'Risky phrase: {i["by"]}', f'{"Email" if i["kind"] == "email" else "Call note"} about {i["lead"]}', 'callreview'))
    for a in AuditEntry.objects.filter(result='alert', at__gte=now - DAY).exclude(action__startswith='compliance.')[:10]:
        out.append(('red', a.event, f'{a.user_label} · {ago(a.at, now)} ago', 'audit'))
    return out


def dashboard(now):
    cases = list(open_cases())
    late = overdue(cases, now)
    leads_total = Lead.objects.count()
    converted = Case.objects.count()
    closed = list(Case.objects.filter(closed_at__isnull=False))
    cycle = round(sum(max(0, (c.closed_at - c.created_at).total_seconds()) for c in closed) / len(closed) / 86400, 1) if closed else None
    by_step = {}
    for c in cases:
        by_step[c.status] = by_step.get(c.status, 0) + 1
    order = [s.value for s in CaseStatus][1:]
    cases_by_agent = list(Case.objects.exclude(agent__isnull=True).values('agent__full_name').annotate(n=Count('id')).order_by('-n'))
    return {
        'kpis': {'leads': leads_total, 'cases': converted, 'conversion': round(converted / max(1, leads_total) * 100), 'open_cases': len(cases),
                 'overdue_cases': len(late), 'tickets_open': Ticket.objects.filter(status='open').count(), 'cycle_days': cycle},
        'billing_connected': True,
        'revenue': revenue(now),
        'exceptions': exceptions(now),
        'by_step': [{'label': STEP_LABEL[s], 'n': by_step[s]} for s in order if s in by_step],
        'by_agent': [{'name': r['agent__full_name'], 'n': r['n']} for r in cases_by_agent],
        'leads_split': {
            'Unassigned': Lead.objects.filter(owner__isnull=True).exclude(status__in=watch.DONE).count(),
            'New': Lead.objects.filter(status='new').count(),
            'Interested · link not sent': Lead.objects.filter(status='interested', case__isnull=True).count(),
            'Lost': Lead.objects.filter(status__in=['not_interested', 'dnc', 'wrong']).count(),
        },
    }


def daily(now):
    """The morning summary, as lines of text plus the list of exceptions."""
    d = dashboard(now)
    k = d['kpis']
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    n = lambda s: Case.objects.filter(status=s).count()
    lines = [f'Leads to cases: {k["leads"]} to {k["cases"]} ({k["conversion"]}% conversion)', f'Open cases: {k["open_cases"]} ({k["overdue_cases"]} overdue)',
             f'Tickets open: {k["tickets_open"]}', f'Average cycle time: {str(k["cycle_days"]) + " d" if k["cycle_days"] is not None else "-"}',
             f'New leads today: {Lead.objects.filter(created_at__gte=start).count()} · Calls today: {LeadCall.objects.filter(at__gte=timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0)).count()}',
             f'Process queue: {n("submitted")} · Billing: {n("billing") + n("paid")} · Signatures pending: {n("esign")}']
    r = d['revenue']
    lines.insert(2, f'Revenue received this month: ${r["month"]:,.2f} (this week ${r["week"]:,.2f}) · Outstanding: ${r["outstanding"]:,.2f} on {r["outstanding_count"]} invoices ({r["overdue"]} overdue)')
    return {'lines': lines, 'exceptions': d['exceptions'], 'billing_connected': True}


def today_state(p, now):
    """Present if the person clocked in today (India time), Absent if they are on the HR list but did not, and '' if they are not an HR employee."""
    from hr import calc
    from hr.models import Attendance, Employee
    if not Employee.objects.filter(profile=p).exists():
        return ''
    return 'Present' if Attendance.objects.filter(profile=p, date=calc.ist(now).date()).exists() else 'Absent'


def scorecards(now):
    from compliance.overview import WATCHED_ROLES
    from accounts.models import Profile
    from esign.models import SignatureRequest

    flags = comp_review.items(scan.rules())
    rows = []
    for p in Profile.objects.filter(role__in=WATCHED_ROLES, status='active').order_by('full_name'):
        mine = [i for i in flags if i['by_id'] == p.pk]
        score = max(0, 100 - sum(i['state'] == 'violation' for i in mine) * 15 - sum(i['state'] == 'open' for i in mine) * 6)
        if p.role == 'caller':
            calls = LeadCall.objects.filter(by=p).count()
            output = f'{calls} call{"" if calls == 1 else "s"} · {Case.objects.filter(agent=p).count()} links shared'
        elif p.role == 'process':
            output = f'{CaseReview.objects.filter(by=p).count()} reviews'
        elif p.role == 'cpa':
            output = f'{Case.objects.filter(quote__by=p).count()} quotes · {Case.objects.filter(exec_cpa=p, status="closed").count()} closed'
        elif p.role == 'billing':
            sent = Invoice.objects.filter(shared_by=p)
            output = f'{sent.count()} invoices sent · ${money(sum(Payment.objects.filter(by=p).values_list("amount", flat=True))):,.2f} recorded'
        else:
            signed = SignatureRequest.objects.filter(Q(sent_by=p) | Q(recorded_by=p) | Q(verified_by=p)).count()
            output = f'{Ticket.objects.filter(owner=p, status="closed").count()} tickets closed · {signed} signature steps'
        rows.append({'id': p.pk, 'name': p.full_name, 'role': p.role, 'output': output, 'compliance': score, 'today': today_state(p, now)})
    return rows
