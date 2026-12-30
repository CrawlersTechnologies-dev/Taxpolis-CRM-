"""D2: Admin -> Referral leads (friends staff added for clients) and the client's own My referrals page."""
import math
import re
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone
from rest_framework import status as http
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

import xlsxio
from accounts import phones
from accounts.models import Profile, Role
from audit import core as audit
from cases.models import CaseStatus
from leads import services as lead_services
from leads.models import Lead, Status
from portal.data import IsClient, own_cases, own_leads
from securedata.scan import sensitive_kind
from signin.staff import IsOwner
from work.models import Notification

from .models import PAYOUT_METHODS, PayoutMethod, Referral, ReferralGrant
from .refmodel import fee_offer, friend_type, priced, rates, rule

STATUS_LABEL = dict(Status.choices)


def stage(lead):
    return 'case' if hasattr(lead, 'case') else lead.status


def row(r):
    lead = r.lead
    return {'lead_id': lead.lead_id, 'name': lead.name, 'phone': phones.shown(lead.phone), 'alt_phone': phones.shown(lead.alt_phone), 'email': lead.email, 'visa': lead.visa,
            'referred_by': r.referrer.lead.name, 'referrer_id': r.referrer.case_id, 'added_by': r.added_by.full_name if r.added_by else '', 'added_role': r.added_by.get_role_display() if r.added_by else '',
            'via': r.via, 'at': r.created_at, 'agent': lead.owner.full_name if lead.owner else '', 'agent_id': lead.owner_id, 'stage': stage(lead),
            'status': 'Became a case' if hasattr(lead, 'case') else STATUS_LABEL.get(lead.status, lead.status), 'notes': lead.notes,
            'approved': r.approved_at is not None, 'approved_by': r.approved_by.full_name if r.approved_by else ''}


def staff_added():
    return Referral.objects.filter(added_by__isnull=False).select_related('lead', 'lead__owner', 'lead__case', 'referrer', 'referrer__lead', 'added_by', 'approved_by').order_by('-created_at', '-pk')


def filtered(p):
    qs = staff_added()
    q = (p.get('q') or '').strip()
    if q:
        digits = ''.join(c for c in q if c.isdigit())
        cond = Q(lead__name__icontains=q) | Q(lead__email__icontains=q) | Q(referrer__lead__name__icontains=q) | Q(lead__lead_id__icontains=q)
        if len(digits) >= 4:
            cond |= Q(lead__phone_key__contains=digits)
        qs = qs.filter(cond)
    ag = p.get('agent')
    if ag == '__none':
        qs = qs.filter(lead__owner__isnull=True)
    elif ag and ag.isdigit():
        qs = qs.filter(lead__owner_id=int(ag))
    st = p.get('status')
    if st == 'case':
        qs = qs.filter(lead__case__isnull=False)
    elif st in Status.values:
        qs = qs.filter(lead__status=st)
    return qs


class ReferralLeadsView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def get(self, request):
        p = request.query_params
        allrows = staff_added()
        rows = [row(r) for r in filtered(p)]
        size = 50
        pages = max(1, math.ceil(len(rows) / size))
        page = min(max(1, int(p['page'])) if p.get('page', '').isdigit() else 1, pages)
        total = allrows.count()
        by = allrows.values('added_by__full_name', 'added_by__role').annotate(n=Count('id')).order_by('-n')
        week = timezone.now() - timedelta(days=7)
        agents = [{'id': a.pk, 'name': a.full_name} for a in Profile.objects.filter(role=Role.CALLER).exclude(status=Profile.Status.DEACTIVATED).order_by('full_name')]
        return Response({'rows': rows[(page - 1) * size:page * size], 'total': len(rows), 'page': page, 'pages': pages, 'agents': agents,
                         'statuses': [{'key': k, 'label': l} for k, l in Status.choices] + [{'key': 'case', 'label': 'Became a case'}],
                         'kpis': {'all': total, 'unassigned': allrows.filter(lead__owner__isnull=True).count(), 'cases': allrows.filter(lead__case__isnull=False).count(),
                                  'week': allrows.filter(created_at__gte=week).count()},
                         'added_by': [{'name': b['added_by__full_name'], 'role': dict(Role.choices).get(b['added_by__role'], ''), 'n': b['n']} for b in by]})


class AssignView(APIView):
    """Assign the ticked friends to one agent, or share them across agents (the agent with the fewest open leads gets each)."""

    permission_classes = APIView.permission_classes + [IsOwner]

    def post(self, request):
        ids = request.data.get('lead_ids')
        to = request.data.get('agent')
        if not isinstance(ids, list) or not ids or len(ids) > 500:
            return Response({'detail': 'Tick at least one friend.'}, status=http.HTTP_400_BAD_REQUEST)
        leads = list(Lead.objects.filter(lead_id__in=[str(i).upper() for i in ids], referral__added_by__isnull=False, case__isnull=True))
        agents = list(Profile.objects.filter(role=Role.CALLER).exclude(status=Profile.Status.DEACTIVATED))
        if to == 'rr':
            if not agents:
                return Response({'detail': 'There are no active agents.'}, status=http.HTTP_400_BAD_REQUEST)
            load = {a.pk: Lead.objects.filter(owner=a, case__isnull=True).count() for a in agents}
            n = 0
            for lead in leads:
                a = min(agents, key=lambda x: (load[x.pk], x.pk))
                n += lead_services.assign([lead], a, request.user)
                load[a.pk] += 1
            target = 'agents (shared)'
        else:
            agent = next((a for a in agents if str(a.pk) == str(to)), None)
            if not agent:
                return Response({'detail': 'Choose an active agent, or share across agents.'}, status=http.HTTP_400_BAD_REQUEST)
            n = lead_services.assign(leads, agent, request.user)
            target = agent.full_name
        audit.record(request, 'referral_leads.assign', f'Assigned {n} referred friends to {target}', f'{len(leads)} referral leads')
        return Response({'assigned': n})


class ApproveView(APIView):
    """The Owner or Compliance approves referred friends, so their agent may call them. POST {lead_ids: [...]}."""

    def post(self, request):
        from django.utils import timezone
        from accounts.models import Role
        from work.models import Notification
        if request.user.role not in (Role.OWNER, Role.COMPLIANCE):
            raise PermissionDenied('Only the Owner or Compliance can approve referred friends.')
        ids = [str(i).upper() for i in (request.data.get('lead_ids') or [])][:1000]
        refs = list(Referral.objects.filter(lead__lead_id__in=ids, approved_at__isnull=True).select_related('lead', 'lead__owner'))
        now = timezone.now()
        for r in refs:
            r.approved_at, r.approved_by = now, request.user
            r.save(update_fields=['approved_at', 'approved_by'])
            if r.lead.owner_id:
                Notification.objects.create(recipient=r.lead.owner, text=f'Referred friend approved: you can call {r.lead.name} now', lead=r.lead)
        if refs:
            audit.record(request, 'referral.approve', f'Approved {len(refs)} referred friend(s) to be called', ', '.join(r.lead.lead_id for r in refs[:20]))
        return Response({'approved': len(refs)})


class ExportView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def get(self, request):
        rows = [row(r) for r in filtered(request.query_params)]
        head = ['Lead ID', 'Name', 'Mobile', 'Alternate mobile', 'Email', 'Visa', 'Referred by', 'Added by', 'Received by', 'Added on', 'Agent', 'Status', 'Notes']
        body = [[r['lead_id'], r['name'], r['phone'], r['alt_phone'], r['email'], r['visa'], r['referred_by'], r['added_by'], r['via'], r['at'].date().isoformat(), r['agent'] or 'Unassigned', r['status'], r['notes']] for r in rows]
        audit.record(request, 'referral_leads.export', f'Exported {len(rows)} referral leads to Excel', result='alert')
        return xlsxio.response(xlsxio.build(head, body, 'Referral leads'), f'taxpolis_referral_leads_{timezone.localdate()}.xlsx')


# ---------------------------------------------------------------- the client's own page
FRIEND_STATUS = {CaseStatus.LINK_SHARED: 'Getting started', CaseStatus.SUBMITTED: 'Documents in', CaseStatus.RESUBMISSION: 'Getting started', CaseStatus.RETURNED: 'Getting started'}


class MyReferralsView(APIView):
    """Referrals & earnings: the client's code and link, the offer, progress, the friends they referred and what each earns."""

    allow_clients = True
    permission_classes = APIView.permission_classes + [IsClient]

    def get(self, request):
        case = own_cases(request.user).first()
        current = rule()
        offer = fee_offer()
        r = rates(current)
        out = {'headline': current.headline, 'sub': current.sub, 'friend_off': float(current.friend_off), 'fee_back_at': current.fee_back_at,
               'rates': [{'key': k, 'label': l, 'desc': d, 'amount': float(r[k])} for k, l, d in __import__('billing.refmodel', fromlist=['TYPES']).TYPES], 'code': None, 'link': None,
               'friends': [], 'successful': 0, 'cash_earned': 0.0, 'cash_paid': 0.0, 'fee_refund': None}
        if not case:
            return Response(out)
        out['code'] = case.ref_code
        out['link'] = f'{settings.PORTAL_URL}/?ref={case.ref_code}'
        refs = list(Referral.objects.filter(referrer__in=own_cases(request.user)).select_related('lead', 'lead__case'))
        rows = priced(refs, current)
        for ref in sorted(refs, key=lambda x: x.created_at, reverse=True):
            p = rows[ref.pk]
            c = getattr(ref.lead, 'case', None)
            out['friends'].append({'name': ref.lead.name, 'state': p['state'], 'ftype': p['ftype'], 'pos': p['pos'], 'fee_count': p['fee_count'], 'amount': float(p['amount']),
                                   'status': FRIEND_STATUS.get(c.status, c.get_status_display()) if c else 'Not started yet', 'since': ref.created_at})
            if p['state'] in ('earned', 'paid') and not p['fee_count']:
                out['cash_earned' if p['state'] == 'earned' else 'cash_paid'] += float(p['amount'])
        out['successful'] = sum(1 for p in rows.values() if p['state'] in ('earned', 'paid'))
        done = ReferralGrant.objects.filter(referrer__in=own_cases(request.user), offer=offer).exists()
        out['fee_refund'] = 'refunded' if done else ('reached' if out['successful'] >= current.fee_back_at else None)
        out['payout'] = payout_json(getattr(case.lead, 'payout_method', None))
        out['payouts'] = payout_history(refs)
        return Response(out)


def payout_json(pm):
    return {'method': pm.method, 'detail': pm.detail, 'updated_at': pm.updated_at} if pm else None


def payout_history(refs):
    """Each time Billing paid this client: the date, how many referrals, the method and the amount. One payment marks them all at once."""
    groups = {}
    for r in refs:
        if r.paid_at and r.paid_amount:
            g = groups.setdefault(r.paid_at, {'at': r.paid_at, 'count': 0, 'method': r.paid_method or 'Not recorded', 'amount': 0.0})
            g['count'] += 1
            g['amount'] += float(r.paid_amount)
    return sorted(groups.values(), key=lambda g: g['at'], reverse=True)


EMAIL = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')


def clean_payout(method, detail):
    """The payout detail for the method, or an error message. A bank transfer takes only the last four digits of the account."""
    detail = ' '.join(str(detail or '').split())
    if method not in PAYOUT_METHODS:
        return None, 'Pick Zelle, PayPal or Bank transfer.'
    if not detail:
        return None, 'Enter where to send the reward.'
    if method == 'Bank transfer (US)':
        digits = re.sub(r'\D', '', detail)
        if len(digits) != 4 or len(detail) > 12:
            return None, 'For a bank transfer enter only the last 4 digits of the account. We confirm the rest with you by phone before paying.'
        return '•••• ' + digits, None
    if sensitive_kind(detail):
        return None, 'Don’t enter an SSN or account number here.'
    if EMAIL.match(detail):
        return detail.lower()[:100], None
    if method == 'Zelle' and len(re.sub(r'\D', '', detail)) in (10, 11) and re.fullmatch(r'[\d\s()+.-]+', detail):
        return detail, None
    return None, 'Enter your Zelle email or US mobile number.' if method == 'Zelle' else 'Enter your PayPal email.'


class PayoutMethodView(APIView):
    """The client sets where their referral rewards go: Zelle, PayPal or a bank transfer (last four digits only). Audited."""

    allow_clients = True
    permission_classes = APIView.permission_classes + [IsClient]

    def put(self, request):
        case = own_cases(request.user).first()
        if not case:
            return Response({'detail': 'Payouts open once you become a client.'}, status=http.HTTP_400_BAD_REQUEST)
        method = request.data.get('method')
        detail, error = clean_payout(method, request.data.get('detail'))
        if error:
            return Response({'detail': error}, status=http.HTTP_400_BAD_REQUEST)
        pm, created = PayoutMethod.objects.update_or_create(lead=case.lead, defaults={'method': method, 'detail': detail})
        audit.record(request, 'portal.payout_method', f'Client {"added" if created else "changed"} their referral payout method ({method})', f'{case.lead.lead_id} · {case.lead.name}')
        return Response(payout_json(pm))


INVITES_PER_DAY = 5


class InviteFriendView(APIView):
    """A client gives us a friend's details directly (name, mobile number, optional email). The friend becomes a lead with the client's agent,
    credited to the client. The client must confirm the friend agreed to be contacted, and can send only a few a day."""

    allow_clients = True
    permission_classes = APIView.permission_classes + [IsClient]

    def post(self, request):
        case = own_cases(request.user).exclude(ref_code='').first()
        if not case:
            return Response({'detail': 'Referrals open once your agent has opened your case.'}, status=http.HTTP_400_BAD_REQUEST)
        d = request.data
        if d.get('consent') is not True:
            return Response({'detail': 'Please confirm your friend agreed to hear from us.'}, status=http.HTTP_400_BAD_REQUEST)
        since = timezone.now() - timedelta(days=1)
        if Referral.objects.filter(referrer=case, via='Client invite', created_at__gt=since).count() >= INVITES_PER_DAY:
            return Response({'detail': f'You can invite {INVITES_PER_DAY} friends a day. Please try again tomorrow, or share your link.'}, status=http.HTTP_429_TOO_MANY_REQUESTS)
        from leads.serializers import LeadWriteSerializer
        s = LeadWriteSerializer(data={**{k: d.get(k) for k in ('name', 'phone', 'email') if d.get(k) not in (None, '')}, 'source': 'REF',
                                      'notes': f'Invited by {case.lead.name} from their portal'})
        s.is_valid(raise_exception=True)
        data = dict(s.validated_data)
        if data.get('phone') and lead_services.phone_key(data['phone']) == case.lead.phone_key:
            return Response({'detail': 'That is your own number. Enter your friend’s number.'}, status=http.HTTP_400_BAD_REQUEST)
        data['owner'] = case.agent
        try:
            with transaction.atomic():
                lead = lead_services.create_lead(request.user, data)
                Referral.objects.create(lead=lead, referrer=case, via='Client invite')
        except lead_services.DuplicateLead:
            # We do not say who it is: only that we already know this person, so a client cannot look people up.
            return Response({'detail': 'We already have your friend’s details. Thank you, we will not add them twice.'}, status=http.HTTP_409_CONFLICT)
        if case.agent:
            Notification.objects.create(recipient=case.agent, lead=lead, text=f'{case.lead.name} invited a friend: {lead.name}')
        audit.record(request, 'portal.invite', 'Client invited a friend', f'{case.case_id} · {lead.lead_id}')
        return Response({'ok': True, 'name': lead.name}, status=http.HTTP_201_CREATED)
