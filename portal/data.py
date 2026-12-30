"""What a signed-in client sees: their own case, their own tickets, and the details on file. Nothing else.

Every query starts from the client's own email (`own_leads`), so there is no way to ask for someone else's case by id."""
from datetime import timedelta

from django.http import Http404
from django.utils import timezone
from rest_framework import status as http
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from rest_framework.permissions import BasePermission

from accounts.models import Role
from audit import core as audit
from cases.models import Case, CaseStatus
from leads.models import Lead
from messaging.models import ClientMessage
from billing import stripe

from . import control
from securedata.models import ProtectedDetails
from securedata.scan import sensitive_kind
from tickets.models import CATEGORIES, Ticket, TicketMessage

# Where each case status sits on the six-step bar the client sees.
CLIENT_STEP = {'link_shared': 0, 'resubmission': 0, 'submitted': 1, 'returned': 1, 'cpa_review': 2, 'billing': 2, 'invoiced': 3, 'paid': 4,
               'in_progress': 4, 'esign': 5, 'verified': 6, 'filed': 6, 'closed': 7}
STEPS = ['Upload documents', 'Review', 'Quote', 'Pay', 'Filing', 'Sign', 'Done']
# What to tell the client about each stage, in plain words.
HEADLINE = {
    'link_shared': ('Upload your documents', 'Your agent will send you a secure upload link. These are the documents we need.'),
    'resubmission': ('Some documents need to be sent again', 'Please send the corrected documents using your secure upload link.'),
    'submitted': ('Documents received', 'Our team is reviewing them. We’ll contact you if anything needs fixing.'),
    'returned': ('Documents under review', 'Our team is checking a few details. Your agent will contact you shortly.'),
    'cpa_review': ('Your CPA is reviewing your documents', 'You’ll receive your quote here once the review is done.'),
    'billing': ('Your CPA is reviewing your documents', 'You’ll receive your invoice here once the review is done.'),
    'invoiced': ('Your invoice is ready', 'Our billing team will contact you with the payment details.'),
    'paid': ('Payment received', 'Thank you. Your CPA will start preparing your return.'),
    'in_progress': ('Your return is being prepared', 'Your CPA is working on it. We’ll email you when it’s ready to sign.'),
    'esign': ('Your return is ready to sign', 'Check your email and sign Form 8879. Our support team can help if you get stuck.'),
    'verified': ('Signature verified', 'Your CPA is completing the final filing steps.'),
    'filed': ('Your return is filed', 'Our support team will share the filing confirmation and next steps with you shortly.'),
    'closed': ('Your return is filed and your case is closed', 'Thank you for choosing Taxpolis.'),
}
SIGNED_WAIT = ('Thank you, you have signed', 'Our support team is checking your signature. Your CPA files your return right after.')
DOC_LABEL = {'missing': 'Needed', 'uploaded': 'Received', 'approved': 'Approved', 'rejected': 'Being checked'}
MAX_TICKETS_PER_HOUR = 5


class IsClient(BasePermission):
    """Only a signed-in client. A staff member whose email happens to match a lead still gets nothing here."""

    message = 'This area is for clients.'

    def has_permission(self, request, view):
        return getattr(request.user, 'role', None) == Role.CLIENT


def own_leads(user):
    return Lead.objects.filter(email_key=user.email)


def own_cases(user):
    return Case.objects.filter(lead__in=own_leads(user)).select_related('lead').order_by('-tax_year', '-created_at')


def own_tickets(user):
    return Ticket.objects.filter(lead__in=own_leads(user)).select_related('lead')


def invoice_json(c):
    inv = getattr(c, 'invoice', None)
    if not inv:
        return None
    quote = getattr(c, 'quote', None)
    payments = list(inv.payments.all())
    return {'number': inv.number, 'sent_at': inv.shared_at, 'lines': (quote.client_lines if quote and quote.client_lines is not None else quote.lines) if quote else [],
            'note': quote.client_note if quote and quote.client_lines is not None else '', 'from_refund': bool(quote and quote.client_lines is not None and quote.from_refund), 'fee': float(inv.fee), 'discount': float(inv.discount),
            'total': float(inv.total), 'paid': float(inv.paid), 'balance': float(inv.balance), 'settled': inv.balance <= 0,
            'can_pay': stripe.configured() and c.status == 'invoiced' and inv.balance > 0,
            'pay_link': inv.pay_link if c.status == 'invoiced' and inv.balance > 0 else '',
            'payments': [{'amount': float(p.amount), 'method': p.method, 'at': p.at} for p in payments]}


def estimate_json(c):
    """The estimate the client was last sent (never a newer draft they haven't been given). Tables only: the fee is on the invoice."""
    sent = list(c.estimate_sends.all())
    if not sent:
        return None
    version = max(s.version for s in sent)
    est = next((e for e in c.estimates.all() if e.version == version), None)
    return {'tables': est.tables} if est else None  # no version number or 'updated' tag: what the team revised stays inside the team


def case_json(c):
    from filing.returncopy import filed_summary  # here, as filing.returncopy uses this module
    head, sub = HEADLINE[c.status]
    inv = getattr(c, 'invoice', None)
    if c.status == 'invoiced' and inv and inv.pay_link and inv.balance > 0:
        sub = 'Use the Pay button below to pay online. Your CPA starts your return once the payment is confirmed.'
    if c.status == 'esign' and hasattr(c, 'signature') and c.signature.status == 'signed':
        head, sub = SIGNED_WAIT
    docs = [{'id': d.pk, 'name': d.name, 'status': d.status, 'label': 'Re-send needed' if d.status == 'missing' and d.remark else DOC_LABEL[d.status],
             'remark': d.remark if d.status == 'missing' else ''} for d in c.docs.all()]
    return {
        'id': c.case_id, 'tax_year': c.tax_year, 'return_type': c.return_type, 'status': c.status, 'status_label': CaseStatus(c.status).label,
        'step': CLIENT_STEP[c.status], 'steps': STEPS, 'headline': head, 'sub': sub, 'client_name': c.lead.name, 'refund': c.refund_status,
        'docs': docs, 'docs_missing': sum(d['status'] == 'missing' for d in docs), 'invoice': invoice_json(c),
        'needs_action': needs_action(c), 'file_no': c.file_no, 'estimate': estimate_json(c),
        'filed': filed_summary(c),
        'sign': {'waiting': c.status == 'esign' and hasattr(c, 'signature') and c.signature.status == 'sent', 'locked': bool(hasattr(c, 'signature') and c.signature.locked_at)},
    }


class MyCaseView(APIView):
    allow_clients = True
    permission_classes = APIView.permission_classes + [IsClient]

    def get(self, request):
        cases = list(own_cases(request.user).select_related('filing_record', 'exec_cpa', 'review_cpa', 'lead__protected').prefetch_related('docs', 'estimates', 'estimate_sends'))
        lead = own_leads(request.user).first()
        emails = []
        if lead:
            msgs = ClientMessage.objects.filter(lead__in=own_leads(request.user), channel='email', direction='out', delivery='sent').order_by('-at')[:6]
            emails = [{'subject': m.subject or '(no subject)', 'body': m.body[:300], 'at': m.at} for m in msgs]
        from .activity import record
        record('portal', lead, cases[0] if cases else None)
        if any(getattr(c, 'invoice', None) or getattr(c, 'quote', None) for c in cases) and control.section_on('fee'):
            record('estimate', lead, next(c for c in cases if getattr(c, 'invoice', None) or getattr(c, 'quote', None)))
        elif control.section_on('estimate') and any(estimate_json(c) for c in cases):
            record('estimate', lead, next(c for c in cases if estimate_json(c)))
        show = {k: control.section_on(k) for k, *_ in control.SECTIONS}
        out = sorted((case_json(c) for c in cases), key=lambda j: (not j['needs_action'], -j['tax_year']))  # the filing waiting for the client comes first
        for c in out:  # a hidden section is left out of what the server sends
            if not show['docs']:
                c['docs'], c['docs_missing'] = [], 0
            if not show['fee']:
                c['invoice'] = None
            if not show['refunds']:
                c['refund'] = None
            if not show['estimate']:
                c['estimate'] = None
        return Response({'cases': out, 'emails': emails if show['emails'] else [], 'name': lead.name if lead else request.user.full_name,
                         'sections': show, 'pages': {k: control.page_on(k) for k, *_ in control.PAGES}, 'banners': control.banners_for(list(cases))})


class MyDetailsView(APIView):
    """The contact details Taxpolis has on file (read-only here). The SSN and bank account are never sent to the browser: only the last four digits."""

    allow_clients = True
    permission_classes = APIView.permission_classes + [IsClient]

    def get(self, request):
        out = []
        for lead in own_leads(request.user).select_related('source'):
            p = ProtectedDetails.objects.filter(lead=lead).first()
            out.append({'name': lead.name, 'email': lead.email, 'phone': lead.phone, 'state': lead.state, 'visa': lead.visa,
                        'ssn_last4': p.ssn_last4 if p else '', 'bank_name': p.bank_name if p else '', 'bank_last4': p.bank_last4 if p else ''})
        return Response({'people': out})


# ---- help requests (tickets) ----

def message_json(m):
    return {'from': 'you' if m.kind == TicketMessage.Kind.CLIENT else 'taxpolis', 'by': m.by.full_name if m.by else '', 'text': m.text, 'at': m.at}


def ticket_json(t):
    msgs = [m for m in t.messages.select_related('by') if m.kind != TicketMessage.Kind.SYSTEM]
    return {'id': t.ticket_id, 'category': t.category, 'subject': t.subject, 'status': 'resolved' if t.status == Ticket.Status.CLOSED else (
        'replied' if any(m.kind == TicketMessage.Kind.AGENT for m in msgs) else 'open'), 'created_at': t.created_at, 'messages': [message_json(m) for m in msgs],
            'resolution': {'note': t.resolution, 'at': t.closed_at} if t.status == Ticket.Status.CLOSED and t.resolution else None}


def check_text(text, what):
    text = (text or '').strip()
    if len(text) < 10:
        raise ValidationError(f'{what} is too short. Tell us a bit more.')
    if len(text) > 2000:
        raise ValidationError(f'{what} is too long.')
    kind = sensitive_kind(text)
    if kind:
        raise ValidationError(f'{what} seems to contain a {kind}. Please remove it: never send an SSN or account number here.')
    return text


class TicketsView(APIView):
    allow_clients = True
    permission_classes = APIView.permission_classes + [IsClient]

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if not control.page_on('phelp'):
            raise PermissionDenied('Help requests are not available right now.')

    def get(self, request):
        tickets = own_tickets(request.user).prefetch_related('messages__by')
        return Response({'tickets': [ticket_json(t) for t in tickets], 'categories': CATEGORIES})

    def post(self, request):
        lead = own_leads(request.user).filter(case__isnull=False).first() or own_leads(request.user).first()
        if not lead:
            raise Http404
        category = request.data.get('category')
        if category not in CATEGORIES:
            raise ValidationError('Choose what it is about.')
        text = check_text(request.data.get('message'), 'Your message')
        if own_tickets(request.user).filter(created_at__gt=timezone.now() - timedelta(hours=1)).count() >= MAX_TICKETS_PER_HOUR:
            raise ValidationError('You have raised several requests in the last hour. Please wait a little or reply to an existing one.')
        t = Ticket.objects.create(lead=lead, subject=f'{category} · {text[:40]}', channel='Portal', category=category,
                                  priority='Urgent' if category == 'IRS notice' else 'Normal', source=Ticket.Source.CLIENT, raised_by=request.user)
        TicketMessage.objects.create(ticket=t, kind=TicketMessage.Kind.CLIENT, text=text, at=t.created_at)
        audit.record(request, 'portal.ticket', 'Client raised a help request', f'{t.ticket_id} · {lead.name}')
        from .activity import record
        record('ticket', lead, None, category)
        return Response(ticket_json(t), status=http.HTTP_201_CREATED)


class TicketReplyView(APIView):
    allow_clients = True
    permission_classes = APIView.permission_classes + [IsClient]

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if not control.page_on('phelp'):
            raise PermissionDenied('Help requests are not available right now.')

    def post(self, request, ticket_id):
        t = own_tickets(request.user).filter(ticket_id=ticket_id.upper()).first()
        if not t:
            raise Http404
        if t.status != Ticket.Status.OPEN:
            raise ValidationError('This request is resolved. Raise a new one if you still need help.')
        text = check_text(request.data.get('text'), 'Your reply')
        TicketMessage.objects.create(ticket=t, kind=TicketMessage.Kind.CLIENT, text=text)
        audit.record(request, 'portal.ticket.reply', 'Client replied to a help request', f'{t.ticket_id}')
        return Response(ticket_json(t))


def needs_action(case):
    from .extras import needs_action as _n
    return _n(case)
