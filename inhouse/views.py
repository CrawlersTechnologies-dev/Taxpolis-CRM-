from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status as http
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Profile, Role
from cases.models import Case
from cases.permissions import visible_cases_queryset
from cases.views import get_case
from leads.models import Lead
from leads.permissions import visible_leads
from visibility import rules

from . import services
from .models import CATEGORIES, PRIORITIES, TEAMS, InhouseTicket

LABEL = services.TEAM_LABEL


def person(p):
    return {'id': p.pk, 'name': p.full_name} if p else None


def row(t, me, now):
    msgs = list(t.messages.all())
    last, first = (msgs[-1] if msgs else None), (msgs[0] if msgs else None)
    return {'id': t.ticket_id, 'team': t.team, 'team_label': LABEL[t.team], 'category': t.category, 'priority': t.priority, 'status': t.status,
            'client': t.lead.name, 'lead_id': t.lead.lead_id, 'case_id': t.case.case_id if t.case else None, 'ref': (t.case.file_no or t.case.case_id) if t.case else t.lead.lead_id,
            'raised_by': t.raised_by.full_name if t.raised_by else '', 'raised_role': t.raised_by.get_role_display() if t.raised_by else '', 'raised_by_id': t.raised_by_id,
            'owner': person(t.owner), 'created_at': t.created_at, 'due_at': t.due_at, 'overdue': t.status != 'resolved' and t.due_at < now, 'closed_at': t.closed_at,
            'closed_by': t.closed_by.full_name if t.closed_by else '', 'last': last.text[:140] if last else '', 'first': first.text[:200] if first else '', 'last_by': (last.by.full_name if last and last.by else ''), 'replies': max(0, len(msgs) - 1), 'from_ticket': t.source_ticket.ticket_id if t.source_ticket else None,
            'mine': t.owner_id == me.pk, 'raised_by_me': t.raised_by_id == me.pk, 'work': services.is_worker(me, t)}


def detail(t, me):
    now = timezone.now()
    d = row(t, me, now)
    d['messages'] = [{'by': m.by.full_name if m.by else '', 'by_id': m.by_id, 'text': m.text, 'at': m.at} for m in t.messages.select_related('by')]
    if t.case_id:
        case = visible_cases_queryset(me, Case.objects.filter(pk=t.case_id).select_related('filing_record__filed_by').prefetch_related('docs', 'filing_record__informed__by')).first()
        if case:
            filing = getattr(case, 'filing_record', None)
            show_irs = rules.irs_mode(me) != 'none'
            d['case_details'] = {
                'status': case.get_status_display(), 'file_no': case.file_no or case.case_id, 'tax_year': case.tax_year,
                'return_type': case.return_type, 'return_kind': 'Amended' if case.return_kind == 'AMD' else 'Regular',
                'file_types': case.file_types or [], 'extension_filed': case.extension_filed,
                'refund_status': case.get_refund_status_display() if case.refund_status else '',
                'documents': [{'name': doc.name, 'status': doc.get_status_display(), 'optional': doc.optional,
                               'uploaded_at': doc.uploaded_at, 'via': doc.via, 'remark': doc.remark}
                              for doc in case.docs.all()],
                'filing': None if not filing else {
                    'filed_at': filing.filed_at, 'method': filing.method,
                    'filed_by': filing.filed_by.full_name if filing.filed_by else '',
                    'irs_visible': show_irs,
                    'federal_status': filing.get_fed_status_display() if show_irs else '', 'federal_updated_at': filing.fed_updated_at if show_irs else None,
                    'state_status': filing.get_state_status_display() if show_irs and filing.state_status else '',
                    'state_updated_at': filing.state_updated_at if show_irs else None,
                    'client_informed': ([{'at': item.at, 'by': item.by.full_name if item.by else '', 'emailed': item.emailed}
                                         for item in filing.informed.all()] if show_irs else []),
                },
            }
    worker = services.is_worker(me, t)
    d['can'] = {'work': worker, 'note': worker or t.raised_by_id == me.pk or me.role == Role.OWNER, 'remind': t.status != 'resolved' and (t.raised_by_id == me.pk or me.role == Role.OWNER),
                'reopen': t.status == 'resolved' and (t.raised_by_id == me.pk or worker)}
    d['people'] = [person(p) for p in Profile.objects.filter(role=t.team, status=Profile.Status.ACTIVE).order_by('full_name')] if t.team != 'caller' else []
    return d


def get_ticket(request, ticket_id):
    return get_object_or_404(services.visible(request.user, InhouseTicket.objects.select_related('lead', 'case', 'owner', 'raised_by', 'closed_by', 'source_ticket')), ticket_id=ticket_id.upper())


class ListView(APIView):
    """The in-house tickets this person may see. view: mine (assigned to me), raised (by me), team (sent to my team), all (everything I may see)."""

    def get(self, request):
        me = request.user
        if me.role not in services.VIEW:
            raise PermissionDenied('In-house tickets are for staff.')
        me.notifications.filter(read_at__isnull=True, target='inhouse').update(read_at=timezone.now())  # opening the list counts as seeing the news
        services.escalate_overdue()
        now = timezone.now()
        qs = list(services.visible(me, InhouseTicket.objects.select_related('lead', 'case', 'owner', 'raised_by', 'closed_by', 'source_ticket')).prefetch_related('messages'))
        rows = [row(t, me, now) for t in qs]
        view = request.query_params.get('view', 'all')
        tests = {'mine': lambda r: r['mine'], 'raised': lambda r: r['raised_by_me'], 'team': lambda r: r['team'] == (request.query_params.get('team') or me.role), 'all': lambda r: True}
        base = [r for r in rows if tests.get(view, tests['all'])(r)]
        flt = request.query_params.get('filter', 'open')
        f = {'open': lambda r: r['status'] != 'resolved', 'unassigned': lambda r: r['status'] != 'resolved' and not r['owner'], 'notstarted': lambda r: r['status'] == 'open', 'late': lambda r: r['overdue'],
             'resolved': lambda r: r['status'] == 'resolved', 'all': lambda r: True}
        shown = sorted([r for r in base if f.get(flt, f['open'])(r)], key=lambda r: ((r['status'] == 'resolved'), r['due_at']))
        week = now - timezone.timedelta(days=7) if hasattr(timezone, 'timedelta') else None
        return Response({'rows': shown[:300], 'view': view, 'filter': flt, 'mode': rules.inhouse_mode(me), 'my_team': me.role if me.role in TEAMS else None,
                         'counts': {k: sum(1 for r in base if fn(r)) for k, fn in f.items()},
                         'views': {k: sum(1 for r in rows if fn(r) and r['status'] != 'resolved') for k, fn in tests.items()},
                         'can_raise': services.can_raise(me), 'teams': [{'key': k, 'label': LABEL[k]} for k in TEAMS], 'categories': CATEGORIES, 'priorities': PRIORITIES,
                         'people': {k: [person(p) for p in Profile.objects.filter(role=k, status=Profile.Status.ACTIVE).order_by('full_name')] for k in TEAMS if k != 'caller'}})

    def post(self, request):
        me, d = request.user, request.data
        if not services.can_raise(me):
            raise PermissionDenied('Your role can’t raise in-house tickets.')
        case = lead = None
        if d.get('case_id'):
            case = get_case(request, str(d['case_id']))
            lead = case.lead
        elif d.get('lead_id'):
            lead = visible_leads(me, Lead.objects.filter(lead_id=str(d['lead_id']).upper())).first()
            if not lead:
                raise ValidationError('We couldn’t find that client. Check the lead ID.')
            case = getattr(lead, 'case', None)
        owner = Profile.objects.filter(pk=d['owner']).first() if str(d.get('owner') or '').isdigit() else None
        t = services.create(request, me, d.get('team'), owner, case, lead, d.get('category'), d.get('priority'), d.get('body'))
        return Response(detail(t, me), status=http.HTTP_201_CREATED)


class MetaView(APIView):
    """What the Raise ticket form needs."""

    def get(self, request):
        return Response({'can_raise': services.can_raise(request.user), 'teams': [{'key': k, 'label': LABEL[k]} for k in TEAMS], 'categories': CATEGORIES, 'priorities': PRIORITIES,
                         'people': {k: [person(p) for p in Profile.objects.filter(role=k, status=Profile.Status.ACTIVE).order_by('full_name')] for k in TEAMS if k != 'caller'}})


class DetailView(APIView):
    def get(self, request, ticket_id):
        return Response(detail(get_ticket(request, ticket_id), request.user))

    def post(self, request, ticket_id):
        t = get_ticket(request, ticket_id)
        d = request.data
        owner_given = 'owner' in d
        owner_id = int(d['owner']) if str(d.get('owner') or '').isdigit() else None
        services.update(request, t, request.user, owner_given, owner_id, d.get('status'), d.get('note'))
        t.refresh_from_db()
        return Response(detail(t, request.user))  # shown even if the change moved it out of this person's own list


class RemindView(APIView):
    def post(self, request, ticket_id):
        t = get_ticket(request, ticket_id)
        services.remind(request, t, request.user)
        return Response(detail(t, request.user))


class ForCaseView(APIView):
    """The in-house tickets about one case or lead, for the panel on its page (only the ones this person may see)."""

    def get(self, request, kind, ref):
        if request.user.role not in services.VIEW:
            return Response({'rows': []})
        if kind == 'case':
            case = get_case(request, ref)
            qs = InhouseTicket.objects.filter(lead=case.lead)
        else:
            lead = visible_leads(request.user, Lead.objects.filter(lead_id=ref.upper())).first()
            if not lead:
                raise PermissionDenied('You can’t see this lead.')
            qs = InhouseTicket.objects.filter(lead=lead)
        now = timezone.now()
        qs = services.visible(request.user, qs.select_related('lead', 'case', 'owner', 'raised_by', 'closed_by', 'source_ticket')).prefetch_related('messages')
        return Response({'rows': [row(t, request.user, now) for t in qs[:20]]})


class SendToTeamView(APIView):
    """Support sends a client ticket on to a team. The team's answer is posted back into that client ticket."""

    def post(self, request, ticket_id):
        from tickets.models import Ticket
        from tickets.permissions import can_work
        if not can_work(request.user):
            raise PermissionDenied('Only the Support team can do this.')
        src = get_object_or_404(Ticket, ticket_id=ticket_id.upper())
        d = request.data
        lead = src.lead
        first = src.messages.filter(kind='client').first()
        body = (str(d.get('body') or '').strip() or (first.text if first else src.subject))
        t = services.create(request, request.user, d.get('team'), None, getattr(lead, 'case', None), lead, d.get('category') or 'Other', d.get('priority') or src.priority if src.priority in PRIORITIES else 'Normal',
                            f'From client ticket {src.ticket_id}: {body}', source_ticket=src)
        from tickets.models import TicketMessage
        TicketMessage.objects.create(ticket=src, kind=TicketMessage.Kind.SYSTEM, by=request.user, text=f'Sent to {LABEL[t.team]} as {t.ticket_id}')
        return Response(detail(t, request.user), status=http.HTTP_201_CREATED)
