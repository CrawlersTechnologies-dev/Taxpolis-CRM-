"""Admin -> New sign-ups: every client who created a portal account, with what they agreed to, who referred them, and who is working them.
Owner only. Assign one or many to an agent, export to Excel (logged)."""
import math
from datetime import timedelta

from django.db.models import Q
from django.utils import timezone
from . import onboarding
from rest_framework import status as http
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

import xlsxio
from accounts import phones
from accounts.models import Profile, Role
from audit import core as audit
from leads import services as lead_services
from leads.models import Lead, Status
from messaging.models import ClientMessage
from signin.staff import IsOwner

from .models import Signup

LOST = [Status.NOT_INTERESTED, Status.WRONG, Status.DNC]
STAGES = [('', 'Any progress'), ('unas', 'Unassigned'), ('nocontact', 'Not contacted yet'), ('contacted', 'Contacted · no documents'), ('case', 'Documents started'), ('lost', 'Lost')]
PERIODS = {'1': 1, '7': 7, '30': 30, '90': 90}


def stage_of(s, contacted_ids):
    lead = s.lead
    if hasattr(lead, 'case'):
        return 'case'
    if lead.owner_id is None:
        return 'unas'
    if lead.status in LOST:
        return 'lost'
    if lead.status == 'new' and lead.pk not in contacted_ids:
        return 'nocontact'
    return 'contacted'


def referrer_name(lead):
    r = getattr(lead, 'referral', None)
    return r.referrer.lead.name if r else ''


def row(s, contacted_ids):
    lead = s.lead
    return {'lead_id': lead.lead_id, 'name': lead.name, 'email': lead.email, 'phone': phones.shown(lead.phone), 'visa': lead.visa, 'state': lead.state,
            'at': s.created_at, 'country': s.country, 'consent': s.consent, 'terms': s.terms_version, 'ref_by': referrer_name(lead),
            'agent': lead.owner.full_name if lead.owner else '', 'agent_id': lead.owner_id, 'stage': stage_of(s, contacted_ids), 'seen': s.seen,
            'case_id': lead.case.case_id if hasattr(lead, 'case') else None, 'status': lead.get_status_display(),
            'verified': True,  # an account is only made once the emailed 6-digit code is entered
            'can_assign': lead.owner_id is None and not hasattr(lead, 'case')}


def contacted_ids():
    """Leads someone has reached out to: a message sent to them or a call logged."""
    from leads.models import LeadCall
    return set(ClientMessage.objects.filter(direction='out').values_list('lead_id', flat=True)) | set(LeadCall.objects.values_list('lead_id', flat=True))


def queryset():
    return Signup.objects.select_related('lead', 'lead__owner', 'lead__source').order_by('-created_at')


def filtered(p):
    qs = queryset()
    q = (p.get('q') or '').strip()
    if q:
        qs = qs.filter(Q(lead__name__icontains=q) | Q(lead__email__icontains=q) | Q(lead__lead_id__icontains=q) | Q(lead__phone_key__contains=''.join(c for c in q if c.isdigit()) or '@@'))
    days = PERIODS.get(p.get('period', '30'))
    if days:
        qs = qs.filter(created_at__gte=timezone.now() - timedelta(days=days))
    if p.get('src') == 'ref':
        qs = qs.filter(lead__referral__isnull=False)
    elif p.get('src') == 'direct':
        qs = qs.filter(lead__referral__isnull=True)
    return qs


def kpis(contacted):
    """The cards at the top: over every sign-up, whatever the filters."""
    every = [row(s, contacted) for s in queryset()]
    today = timezone.localdate()
    week = timezone.now() - timedelta(days=7)
    started = sum(1 for r in every if r['stage'] == 'case')
    return {'today': sum(1 for r in every if timezone.localtime(r['at']).date() == today), 'week': sum(1 for r in every if r['at'] >= week),
            'unseen': sum(1 for r in every if not r['seen']), 'unassigned': sum(1 for r in every if r['stage'] == 'unas'),
            'nocontact': sum(1 for r in every if r['stage'] == 'nocontact'), 'started': started,
            'started_pct': round(started * 100 / len(every)) if every else 0, 'referred': sum(1 for r in every if r['ref_by']), 'all': len(every)}


class SignupsView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def get(self, request):
        p = request.query_params
        base = filtered(p)
        contacted = contacted_ids()
        rows = [row(s, contacted) for s in base]
        stage = p.get('stage', '')
        counts = {k: sum(1 for r in rows if r['stage'] == k) for k, _ in STAGES if k}
        shown = [r for r in rows if not stage or r['stage'] == stage]
        size = 50
        pages = max(1, math.ceil(len(shown) / size))
        page = min(max(1, int(p['page'])) if p.get('page', '').isdigit() else 1, pages)
        agents = [{'id': a.pk, 'name': a.full_name} for a in Profile.objects.filter(role=Role.CALLER).exclude(status=Profile.Status.DEACTIVATED).order_by('full_name')]
        return Response({'rows': shown[(page - 1) * size:page * size], 'total': len(shown), 'page': page, 'pages': pages, 'stages': STAGES, 'counts': counts,
                         'kpis': kpis(contacted), 'agents': agents})


class DetailView(APIView):
    """One sign-up, for the pop-up: account, verification and consent, referral, follow-up and recent activity. Opening it marks it seen."""
    permission_classes = APIView.permission_classes + [IsOwner]

    def get(self, request, lead_id):
        s = queryset().filter(lead__lead_id=lead_id.upper()).first()
        if not s:
            return Response({'detail': 'No such sign-up.'}, status=http.HTTP_404_NOT_FOUND)
        if not s.seen:
            Signup.objects.filter(pk=s.pk).update(seen=True)
        lead = s.lead
        out = row(s, contacted_ids())
        calls = lead.calls.all()
        last = max([lead.last_touch_at, s.created_at] + [c.at for c in calls[:1]])
        out.update({'seen': True, 'ref_entered': s.ref_code, 'new_lead': s.new_lead,
                    'consent_by': {'call': lead.consent_call, 'whatsapp': lead.consent_whatsapp, 'sms': lead.consent_sms},
                    'calls': calls.count(), 'last_activity': last,
                    'answers': onboarding.readable(s.answers, s.feedback), 'feedback_note': s.feedback_note,
                    'activity': [{'text': e.text, 'at': e.at} for e in lead.events.all()[:5]]})
        return Response(out)


class SeenView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def post(self, request, lead_id):
        Signup.objects.filter(lead__lead_id=lead_id.upper()).update(seen=True)
        return Response({'ok': True})


class AssignView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def post(self, request):
        ids = request.data.get('lead_ids')
        active = Profile.objects.filter(role=Role.CALLER).exclude(status=Profile.Status.DEACTIVATED)
        share = request.data.get('agent') == 'share'
        agent = None if share else active.filter(pk=request.data.get('agent') if str(request.data.get('agent')).isdigit() else 0).first()
        agents = list(active.order_by('full_name')) if share else [agent] if agent else []
        if not isinstance(ids, list) or not ids or len(ids) > 500 or not agents:
            return Response({'detail': 'Choose sign-ups and an active agent.'}, status=http.HTTP_400_BAD_REQUEST)
        leads = list(Lead.objects.filter(lead_id__in=[str(i).upper() for i in ids], signup__isnull=False).order_by('created_at'))
        if share:
            # Share across agents: each sign-up goes to whoever has the fewest open leads (no case yet) at that moment.
            load = {a.pk: Lead.objects.filter(owner=a, case__isnull=True).count() for a in agents}
            n = 0
            for lead in leads:
                a = min(agents, key=lambda x: (load[x.pk], x.full_name))
                got = lead_services.assign([lead], a, request.user)
                load[a.pk] += got
                n += got
            who = 'shared across agents'
        else:
            n = lead_services.assign(leads, agent, request.user)
            who = agent.full_name
        Signup.objects.filter(lead__in=leads).update(seen=True)
        audit.record(request, 'signup.assign', f'Assigned {n} new sign-ups to {who}' if not share else f'{n} new sign-ups {who}', f'{len(leads)} sign-ups')
        return Response({'assigned': n})


class ExportView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def get(self, request):
        contacted = contacted_ids()
        stage_label = dict(STAGES)
        rows = [row(s, contacted) for s in filtered(request.query_params)]
        stage = request.query_params.get('stage', '')
        rows = [r for r in rows if not stage or r['stage'] == stage]
        head = ['Lead ID', 'Name', 'Email', 'Phone', 'Visa', 'State', 'Signed up', 'Country', 'Agreed to be contacted', 'Referred by', 'Agent', 'Progress']
        body = [[r['lead_id'], r['name'], r['email'], r['phone'], r['visa'], r['state'], r['at'].date().isoformat(), r['country'], 'Yes' if r['consent'] else 'No', r['ref_by'], r['agent'] or 'Unassigned',
                 stage_label[r['stage']]] for r in rows]
        audit.record(request, 'signup.export', f'Exported {len(rows)} new sign-ups to Excel', result='alert')  # it holds personal details
        return xlsxio.response(xlsxio.build(head, body, 'New sign-ups'), f'taxpolis_new_signups_{timezone.localdate()}.xlsx')
