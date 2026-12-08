"""Leaderboards, the Owner's team report and the employee health score. Everything is counted live from the real records."""
from datetime import timedelta

from django.db.models import Q, Sum

from accounts.models import Profile, Role
from hr import calc

PERIODS = {'1': 'Today', '7': 'Last 7 days', '30': 'Last 30 days', '': 'Whole season'}


def since_for(period, now):
    if period == '1':
        return calc.ist(now).replace(hour=0, minute=0, second=0, microsecond=0)
    if period in ('7', '30'):
        return now - timedelta(days=int(period))
    return None


def _w(since, field):
    return {f'{field}__gte': since} if since else {}


def _money(v):
    return float(v or 0)


def people(role):
    return list(Profile.objects.filter(role=role, status='active').order_by('full_name'))


def _avg_minutes(pairs):
    vals = [(b - a).total_seconds() / 60 for a, b in pairs if a and b and b > a]
    return round(sum(vals) / len(vals), 1) if vals else None


# ---- one person's numbers, per team ----

def agent(u, since):
    from billing.models import Payment
    from cases.models import Case
    from filing.models import CaseFiling
    from leads.models import Lead, LeadCall
    new_leads = Lead.objects.filter(Q(owner=u) | Q(second_agent=u), **_w(since, 'created_at'))
    leads = new_leads.count()
    # Conversion: of the new leads in the period, how many have become cases (got a file number). Like with like, so never over 100%.
    won_new = new_leads.filter(case__file_no__isnull=False).distinct().count()
    notes = LeadCall.objects.filter(by=u, **_w(since, 'at'))
    cases = Case.objects.filter(agent=u, **_w(since, 'created_at'))
    pays = Payment.objects.filter(invoice__case__agent=u, **_w(since, 'at'))
    conv = cases.filter(file_no__isnull=False).count()
    return {'leads': leads, 'calls': notes.count(), 'reach': notes.values('lead').distinct().count(), 'links': cases.count(), 'conv': conv,
            'paid': pays.values('invoice__case').distinct().count(),
            'filed': CaseFiling.objects.filter(case__agent=u, **_w(since, 'filed_at')).count(),
            'rev': _money(pays.aggregate(s=Sum('amount'))['s']), 'won_new': won_new, 'rate': round(won_new / leads * 100, 1) if leads else None}


def billing(u, since):
    from billing.models import BillingCall, Invoice, Payment
    sent = Invoice.objects.filter(shared_by=u, **_w(since, 'shared_at'))
    pays = Payment.objects.filter(invoice__shared_by=u, **_w(since, 'at'))
    closed = [i for i in Invoice.objects.filter(shared_by=u, id__in=pays.values('invoice')).prefetch_related('payments') if i.balance <= 0]
    sent_ids = set(sent.values_list('pk', flat=True))
    return {'sent': len(sent_ids), 'close': len(closed), 'rev': _money(pays.aggregate(s=Sum('amount'))['s']),
            'disc': _money(sent.aggregate(s=Sum('discount'))['s']), 'conf': Payment.objects.filter(by=u, **_w(since, 'at')).count(),
            'calls': BillingCall.objects.filter(by=u, **_w(since, 'at')).count(),
            'rate': round(len([i for i in closed if i.pk in sent_ids]) / len(sent_ids) * 100) if sent_ids else None}


def process(u, since):
    from cases.models import CaseReview
    r = CaseReview.objects.filter(by=u, **_w(since, 'at'))
    n, ok = r.count(), r.filter(result='approved').count()
    return {'done': n, 'appr': ok, 'ret': n - ok, 'rate': round(ok / n * 100) if n else None}


def cpa(u, since):
    from billing.models import Payment
    from cases.models import Case, CaseQuote
    from filing.models import CaseFiling
    mine = Q(exec_cpa=u) | Q(review_cpa=u)
    pays = Payment.objects.filter(invoice__case__in=Case.objects.filter(mine), **_w(since, 'at'))
    return {'est': CaseQuote.objects.filter(by=u, **_w(since, 'created_at')).count(),
            'filed': CaseFiling.objects.filter(filed_by=u, **_w(since, 'filed_at')).count(),
            'closed': Case.objects.filter(mine, status='closed', **_w(since, 'closed_at')).count(),
            'rev': _money(pays.aggregate(s=Sum('amount'))['s']),
            'open': Case.objects.filter(mine, status__in=['cpa_review', 'in_progress', 'verified']).count()}


def support(u, since):
    from tickets.models import Ticket
    done = list(Ticket.objects.filter(owner=u, status='closed', **_w(since, 'closed_at')))
    got = Ticket.objects.filter(owner=u, **_w(since, 'created_at'))
    n_got = got.count()
    cs = [t.csat for t in done if t.csat]
    return {'res': len(done), 'asg': n_got, 'open': Ticket.objects.filter(owner=u).exclude(status='closed').count(),
            'fr': _avg_minutes([(t.created_at, t.first_response_at) for t in got]), 'rt': _avg_minutes([(t.created_at, t.closed_at) for t in done]),
            'csat': round(sum(cs) / len(cs), 1) if cs else None,
            'rate': round(got.filter(status='closed').count() / n_got * 100) if n_got else None}


# team -> (role, per-person function, title, columns [(key, label, kind)], ranking choices [(key, label, lower_is_better)], team-report columns, main measure)
TEAMS = {
    'agents': (Role.CALLER, agent, 'Agents',
               [('leads', 'New leads', 'n'), ('calls', 'Calls', 'n'), ('reach', 'Reached', 'n'), ('links', 'Links sent', 'n'), ('conv', 'Converted to cases', 'n'),
                ('rate', 'Conversion', '%'), ('paid', 'Paying', 'n'), ('filed', 'Filed', 'n'), ('rev', 'Collected', '$')],
               [('conv', 'Converted to cases', 0), ('rate', 'Conversion rate', 0), ('paid', 'Paying clients', 0), ('calls', 'Calls made', 0), ('links', 'Document links shared', 0)],
               ['calls', 'reach', 'links', 'conv', 'paid', 'rev'], 'conv'),
    'billing': (Role.BILLING, billing, 'Billing',
                [('sent', 'Invoices sent', 'n'), ('close', 'Closings', 'n'), ('rate', 'Collection rate', '%'), ('rev', 'Revenue', '$'), ('disc', 'Discounts', '$'),
                 ('conf', 'Payments confirmed', 'n'), ('calls', 'Calls logged', 'n')],
                [('rev', 'Revenue collected', 0), ('close', 'Closings', 0), ('rate', 'Collection rate', 0), ('sent', 'Invoices sent', 0)],
                ['sent', 'close', 'rev', 'conf'], 'close'),
    'process': (Role.PROCESS, process, 'Process',
                [('done', 'Reviewed', 'n'), ('appr', 'Approved', 'n'), ('ret', 'Returned', 'n'), ('rate', 'Approval rate', '%')],
                [('done', 'Files reviewed', 0), ('appr', 'Approved', 0), ('rate', 'Approval rate', 0)],
                ['done', 'appr', 'ret'], 'done'),
    'cpa': (Role.CPA, cpa, 'CPA',
            [('est', 'Estimates', 'n'), ('filed', 'Returns filed', 'n'), ('closed', 'Closed', 'n'), ('rev', 'Fee revenue', '$'), ('open', 'Open now', 'n')],
            [('filed', 'Returns filed', 0), ('est', 'Estimates prepared', 0), ('closed', 'Cases closed', 0), ('rev', 'Fee revenue', 0)],
            ['est', 'filed', 'closed', 'rev'], 'filed'),
    'support': (Role.SUPPORT, support, 'Support',
                [('res', 'Resolved', 'n'), ('asg', 'Assigned', 'n'), ('rate', 'Resolve rate', '%'), ('open', 'Open now', 'n'),
                 ('fr', 'First response', 'dur'), ('rt', 'Resolution time', 'dur'), ('csat', 'CSAT', 'star')],
                [('res', 'Tickets resolved', 0), ('fr', 'Fastest first response', 1), ('rt', 'Fastest resolution', 1), ('csat', 'Best CSAT', 0)],
                ['res', 'open', 'asg'], 'res'),
}
TEAM_ROLES = {k: v[0] for k, v in TEAMS.items()}


def allowed(user, team):
    # The agent leaderboard is also shown to the back-office teams (as in the prototype); every other board is for its own team and the Owner.
    return user.role in (Role.OWNER, Role.COMPLIANCE) or TEAM_ROLES[team] == user.role or (TEAM_ROLES[team] == Role.CALLER and user.role in (Role.PROCESS, Role.BILLING, Role.CPA, Role.SUPPORT))


def can_fee(user):
    from visibility.rules import can_see_fee
    return can_see_fee(user, 'cur')


def rows_for(team, since):
    role, fn = TEAMS[team][0], TEAMS[team][1]
    return [{'id': p.pk, 'name': p.full_name, **fn(p, since)} for p in people(role)]


def sort_rows(rows, key, low=False):
    have = sorted((r for r in rows if r.get(key) is not None), key=lambda r: (r[key] if low else -r[key], r['name']))
    return have + [r for r in rows if r.get(key) is None]


def board(team, period, rank, user, now):
    title, cols, ranks = TEAMS[team][2], TEAMS[team][3], TEAMS[team][4]
    since = since_for(period, now)
    fee = can_fee(user)
    cols = [c for c in cols if fee or c[2] != '$']
    ranks = [r for r in ranks if fee or r[0] != 'rev']
    key = rank if rank in {r[0] for r in ranks} else ranks[0][0]
    rows = sort_rows(rows_for(team, since), key, bool(next(r[2] for r in ranks if r[0] == key)))
    for r in rows:
        r['me'] = r['id'] == user.pk
        if not fee:
            r.pop('rev', None), r.pop('disc', None)
    out = {'team': team, 'title': title, 'period': period, 'periods': [{'key': k, 'label': v} for k, v in PERIODS.items()], 'rank': key,
           'ranks': [{'key': r[0], 'label': r[1], 'low': bool(r[2])} for r in ranks], 'columns': [{'key': c[0], 'label': c[1], 'kind': c[2]} for c in cols],
           'rows': rows, 'fees': fee, 'kpis': kpis(team, rows, fee)}
    if team == 'billing':
        out['agents'] = agent_closings(since, fee)
    return out


def kpis(team, rows, fee):
    t = lambda k: sum(r.get(k) or 0 for r in rows)
    if team == 'agents':
        leads, conv = t('leads'), t('conv')
        return [{'l': 'Converted to cases', 'v': conv}, {'l': 'Conversion rate', 'v': f'{round(t("won_new") / leads * 100, 1)}%' if leads else '—', 'd': f'{leads} new leads'},
                {'l': 'Paying clients', 'v': t('paid'), 'd': f'${t("rev"):,.0f} collected' if fee else ''}, {'l': 'Calls made', 'v': t('calls'), 'd': f'{t("reach")} leads reached'}]
    if team == 'billing':
        return [{'l': 'Invoices sent', 'v': t('sent')}, {'l': 'Closings', 'v': t('close')}, {'l': 'Revenue collected', 'v': f'${t("rev"):,.0f}' if fee else '—'},
                {'l': 'Payments confirmed', 'v': t('conf')}]
    if team == 'process':
        from cases.models import Case
        return [{'l': 'Files reviewed', 'v': t('done')}, {'l': 'Approved', 'v': t('appr')}, {'l': 'Returned to agent', 'v': t('ret')},
                {'l': 'Waiting for review', 'v': Case.objects.filter(status='submitted').count(), 'd': 'now'}]
    if team == 'cpa':
        return [{'l': 'Estimates prepared', 'v': t('est')}, {'l': 'Returns filed', 'v': t('filed')}, {'l': 'Cases closed', 'v': t('closed')}, {'l': 'Open files', 'v': t('open'), 'd': 'with CPAs now'}]
    fr = [r['fr'] for r in rows if r.get('fr') is not None]
    cs = [r['csat'] for r in rows if r.get('csat') is not None]
    return [{'l': 'Tickets resolved', 'v': t('res')}, {'l': 'Open now', 'v': t('open')},
            {'l': 'Avg first response', 'v': f'{round(sum(fr) / len(fr))} min' if fr else '—'}, {'l': 'CSAT', 'v': f'{round(sum(cs) / len(cs), 1)} / 5' if cs else '—'}]


def agent_closings(since, fee):
    """Billing also sees which agents closed the most clients (paid in full) and brought in the most."""
    from billing.models import Invoice
    out = []
    for p in people(Role.CALLER):
        paid = [i for i in Invoice.objects.filter(case__agent=p, payments__isnull=False, **_w(since, 'payments__at')).distinct().prefetch_related('payments') if i.balance <= 0]
        fees = [float(i.paid) for i in paid]
        pend = list(Invoice.objects.filter(case__agent=p, case__status='invoiced'))
        row = {'name': p.full_name, 'close': len(paid), 'pend': len(pend)}
        if fee:
            row.update({'rev': sum(fees), 'avg': round(sum(fees) / len(fees), 2) if fees else None, 'top': max(fees) if fees else None, 'pend_amt': sum(float(i.balance) for i in pend)})
        out.append(row)
    out.sort(key=lambda r: (-(r.get('rev') or r['close']), r['name']))
    return out


# ---- Owner: team report ----

def team_report(period, now):
    since = since_for(period, now)
    out = []
    for team, (role, fn, title, cols, ranks, report_cols, main) in TEAMS.items():
        lookup = {c[0]: c for c in cols}
        rows = rows_for(team, since)
        out.append({'team': team, 'title': title, 'main': main, 'columns': [{'key': k, 'label': lookup[k][1], 'kind': lookup[k][2]} for k in report_cols],
                    'rows': rows, 'total': {k: sum(r.get(k) or 0 for r in rows) for k in report_cols}})
    return out


def season():
    from billing.models import Invoice, Payment
    from cases.models import Case
    from filing.models import CaseFiling
    from tickets.models import Ticket
    closed = sum(1 for i in Invoice.objects.prefetch_related('payments') if i.payments.all() and i.balance <= 0)
    return [{'l': 'Closings (paid in full)', 'v': closed}, {'l': 'Revenue collected', 'v': f'${_money(Payment.objects.aggregate(s=Sum("amount"))["s"]):,.0f}'},
            {'l': 'Leads converted to cases', 'v': Case.objects.filter(file_no__isnull=False).count()}, {'l': 'Returns filed', 'v': CaseFiling.objects.count()},
            {'l': 'Tickets resolved', 'v': Ticket.objects.filter(status='closed').count()}]


# ---- Owner: employee health (attendance 40%, output against the team 40%, overdue work 20%) ----

def health(now):
    from hr.models import Attendance
    from inhouse.models import InhouseTicket
    from work.models import Task
    since = now - timedelta(days=30)
    out = []
    for team, (role, fn, title, cols, ranks, report_cols, main) in TEAMS.items():
        rows = rows_for(team, since)
        best = max([r.get(main) or 0 for r in rows] + [1])
        label = next(c[1] for c in cols if c[0] == main)
        for r in rows:
            att = list(Attendance.objects.filter(profile_id=r['id'], clock_in__gte=since))
            days = len(att)
            hours = sum(calc.worked_minutes(a, now) for a in att) / days / 60 if days else 0
            late = sum(1 for a in att if a.late_minutes > 10)
            auto = sum(1 for a in att if a.auto_closed)
            att_score = max(0, min(100, round(min(1, days / 22) * 70 + min(1, hours / 8) * 30 - late * 3 - auto * 5)))
            out_score = round((r.get(main) or 0) / best * 100)
            overdue = (Task.objects.filter(assignee_id=r['id'], done=False, due_at__lt=now).count()
                       + InhouseTicket.objects.filter(owner_id=r['id'], due_at__lt=now).exclude(status='resolved').count())
            back = max(0, 100 - overdue * 15)
            out.append({'id': r['id'], 'name': r['name'], 'team': team, 'team_label': title, 'main': label, 'main_value': r.get(main) or 0, 'days': days, 'hours': round(hours, 1),
                        'late': late, 'auto': auto, 'overdue': overdue, 'att_score': att_score, 'out_score': out_score, 'back_score': back,
                        'score': round(att_score * .4 + out_score * .4 + back * .2)})
    out.sort(key=lambda x: (-x['score'], x['name']))
    return out


# ---- Owner: one person in a pop-up (from Team report, Employee health and Scorecards) ----

def person(p, user, now):
    """A person's numbers for the last 30 days (by their team), today's attendance, the last 30 days of attendance,
    their open and overdue tasks, and the last 10 things they did on cases."""
    from cases.models import CaseEvent
    from hr.models import Attendance
    from inhouse.models import InhouseTicket
    from work.models import Task
    since = now - timedelta(days=30)
    team = next((k for k, v in TEAMS.items() if v[0] == p.role), None)
    numbers = []
    if team:
        fee = can_fee(user)
        vals = TEAMS[team][1](p, since)
        numbers = [{'key': k, 'label': label, 'kind': kind, 'value': vals.get(k)} for k, label, kind in TEAMS[team][3] if fee or kind != '$']
    # today
    open_row = Attendance.objects.filter(profile=p, clock_out__isnull=True).order_by('-clock_in').first()
    if open_row:
        today = {'state': 'break' if open_row.break_started else 'working', 'since': open_row.clock_in, 'late': open_row.late_minutes}
    else:
        done = Attendance.objects.filter(profile=p, date=calc.ist(now).date()).first()
        today = {'state': 'out', 'since': done.clock_out, 'late': done.late_minutes} if done else {'state': 'none', 'since': None, 'late': 0}
    att = list(Attendance.objects.filter(profile=p, clock_in__gte=since))
    worked = sum(calc.worked_minutes(a, now) for a in att)
    tasks = Task.objects.filter(assignee=p, done=False)
    inhouse = InhouseTicket.objects.filter(owner=p).exclude(status='resolved')
    work = (CaseEvent.objects.filter(by=p).select_related('case__lead').order_by('-at', '-id')[:10])
    return {
        'id': p.pk, 'name': p.full_name, 'role': p.role, 'role_label': p.get_role_display(), 'team': TEAMS[team][2] if team else '',
        'numbers': numbers, 'today': today,
        'month': {'days': len(att), 'late': sum(1 for a in att if a.late_minutes > 10), 'auto': sum(1 for a in att if a.auto_closed), 'minutes': worked},
        'open_tasks': tasks.count() + inhouse.count(),
        'overdue': tasks.filter(due_at__lt=now).count() + inhouse.filter(due_at__lt=now).count(),
        'recent': [{'case': e.case.case_id, 'client': e.case.lead.name, 'text': e.text[:200], 'at': e.at} for e in work],
    }
