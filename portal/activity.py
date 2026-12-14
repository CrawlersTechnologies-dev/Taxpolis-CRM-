"""What clients do (sign up, open the link, upload, submit, visit the portal, view the estimate, sign, pay, check their refund, update their
notes, raise a request). Each action is recorded, the right staff hear about it, and the Owner gets a report. Never holds a document,
a number or an answer: only that it happened, and a short harmless label."""
from datetime import timedelta

from django.db import models
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Profile, Role
from signin.staff import IsOwner
from work.models import Notification

EVENTS = {
    'signup': ('Signed up', 'blue'), 'link': ('Opened the document link', ''), 'upload': ('Uploaded a document', 'green'), 'submit': ('Submitted documents', 'green'),
    'portal': ('Visited the portal', ''), 'estimate': ('Viewed the estimate', ''), 'sign': ('Signed Form 8879', 'green'), 'pay': ('Paid the invoice', 'green'),
    'refund': ('Checked refund status', 'amber'), 'details': ('Updated the tax notes sheet', 'blue'), 'bank': ('Added bank details', 'blue'), 'ticket': ('Raised a request', 'amber'),
}
# who hears about it: the agent on the file, or everyone with that role
NOTIFY = {'signup': ['owner'], 'upload': ['agent'], 'submit': ['agent', 'process'], 'sign': ['support', 'agent'], 'pay': ['billing', 'agent'], 'refund': ['agent'], 'details': ['agent'],
          'bank': ['billing', 'agent'], 'ticket': []}
ONCE_A_DAY = {'portal', 'estimate', 'refund'}       # these are logged once per client per day
NOTICE_GAP = timedelta(minutes=30)                   # the same notice for the same client is not repeated within this time


class ClientActivity(models.Model):
    event = models.CharField(max_length=12, choices=[(k, v[0]) for k, v in EVENTS.items()], db_index=True)
    lead = models.ForeignKey('leads.Lead', on_delete=models.CASCADE, related_name='activity')
    case = models.ForeignKey('cases.Case', null=True, blank=True, on_delete=models.CASCADE, related_name='activity')
    detail = models.CharField(max_length=120, blank=True)
    at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ['-at', '-id']


def record(event, lead, case=None, detail=''):
    """Note that a client did something, and tell the right people. Never raises: this must not break what the client was doing."""
    try:
        if event not in EVENTS or lead is None:
            return None
        now = timezone.now()
        if event in ONCE_A_DAY and ClientActivity.objects.filter(event=event, lead=lead, at__gte=now.replace(hour=0, minute=0, second=0, microsecond=0)).exists():
            return None
        row = ClientActivity.objects.create(event=event, lead=lead, case=case, detail=str(detail or '')[:120], at=now)
        text = f'{lead.name} {EVENTS[event][0].lower()}' + (f' · {row.detail}' if row.detail else '')
        agent = (case.agent if case else None) or lead.owner
        for who in NOTIFY.get(event, []):
            people = [agent] if who == 'agent' else list(Profile.objects.filter(role=who, status=Profile.Status.ACTIVE))
            for p in [x for x in people if x]:
                base = f'{lead.name} {EVENTS[event][0].lower()}'
                if Notification.objects.filter(recipient=p, lead=lead, text__startswith=base, created_at__gte=now - NOTICE_GAP).exists():
                    continue
                Notification.objects.create(recipient=p, lead=lead, text=text[:300])
        return row
    except Exception:  # noqa: BLE001  (a note about activity must never stop the client's action)
        return None


def row_json(a):
    return {'event': a.event, 'label': EVENTS[a.event][0], 'tone': EVENTS[a.event][1], 'detail': a.detail, 'at': a.at, 'name': a.lead.name, 'lead_id': a.lead.lead_id,
            'case_id': a.case.case_id if a.case else None, 'agent': (a.case.agent.full_name if a.case and a.case.agent else (a.lead.owner.full_name if a.lead.owner else ''))}


class ReportView(APIView):
    """Owner -> Client activity: everything clients did, with counts and filters."""

    permission_classes = APIView.permission_classes + [IsOwner]

    def get(self, request):
        p = request.query_params
        days = int(p['days']) if p.get('days', '').isdigit() and 0 < int(p['days']) <= 365 else 7
        if (p.get('q') or '').strip():
            days = 365  # searching for one client looks back a whole year, not only the chosen period
        qs = ClientActivity.objects.filter(at__gte=timezone.now() - timedelta(days=days)).select_related('lead', 'lead__owner', 'case', 'case__agent')
        counts = {e: 0 for e in EVENTS}
        for e, n in qs.values_list('event').annotate(n=models.Count('id')):
            counts[e] = n
        if p.get('event') in EVENTS:
            qs = qs.filter(event=p['event'])
        if p.get('q'):
            q = p['q'].strip()
            qs = qs.filter(models.Q(lead__name__icontains=q) | models.Q(lead__lead_id__icontains=q) | models.Q(lead__email__icontains=q)
                           | models.Q(case__file_no__icontains=q) | models.Q(case__case_id__icontains=q))
        clients = ClientActivity.objects.filter(at__gte=timezone.now() - timedelta(days=days)).values('lead').distinct().count()
        return Response({'days': days, 'counts': counts, 'labels': {k: v[0] for k, v in EVENTS.items()}, 'clients': clients, 'total': sum(counts.values()),
                         'rows': [row_json(a) for a in qs[:200]]})


class LeadActivityView(APIView):
    """The activity panel on a lead page: only for people who may see that lead."""

    def get(self, request, lead_id):
        from leads.permissions import can, visible_leads
        from leads.models import Lead
        lead = visible_leads(request.user, Lead.objects.filter(lead_id=lead_id.upper())).first()
        if not lead or not can(request.user, 'view', lead):
            raise PermissionDenied('You can’t see this lead.')
        return Response({'rows': [row_json(a) for a in lead.activity.select_related('lead', 'lead__owner', 'case', 'case__agent')[:30]]})


class CaseActivityView(APIView):
    def get(self, request, case_id):
        from cases.views import get_case
        case = get_case(request, case_id)
        rows = ClientActivity.objects.filter(lead=case.lead).select_related('lead', 'lead__owner', 'case', 'case__agent')[:30]
        return Response({'rows': [row_json(a) for a in rows]})


class ClientEventView(APIView):
    """The portal tells us about the one thing only the browser can see: the client opened the IRS refund page."""

    allow_clients = True

    def post(self, request):
        from .data import IsClient, own_cases, own_leads
        if request.user.role != Role.CLIENT:
            raise PermissionDenied('Only clients can do this.')
        if request.data.get('event') != 'refund':
            raise ValidationError('Unknown event.')
        lead = own_leads(request.user).first()
        case = own_cases(request.user).first()
        record('refund', lead, case, 'state' if str(request.data.get('detail')) == 'state' else 'IRS')
        return Response({'ok': True})
