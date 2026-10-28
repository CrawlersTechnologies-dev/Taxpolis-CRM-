"""HR letters. Offers go to a candidate by email; every other letter goes to an employee's My HR page, where they open and sign or acknowledge it."""
from datetime import date, timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.http import Http404
from django.utils import timezone
from rest_framework import serializers, status as http
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.roleperms import has
from audit import core as audit
from work.models import Notification

from . import appraisals
from .models import DESIGNATIONS, LETTER_TYPES, SIGNED_TYPES, Appraisal, Employee, Letter
from .views import get_employee, require_manager

OPEN = ('Sent', 'Viewed')
OFFER_DAYS = 7


def inr(n):
    return f'₹{int(n):,}'


def fdate(d):
    return d.strftime('%d %B %Y') if d else ''


def to_name(l):
    return l.employee.profile.full_name if l.employee else l.cand_name


def body(l):
    """The text of the letter, as paragraphs."""
    n = to_name(l)
    first = n.split()[0] if n else ''
    e = l.employee
    amount = int(l.amount) if l.amount else 0
    if l.kind == 'offer':
        text = (f'Dear {n},\n\nWe are pleased to offer you the position of {l.cand_designation} at Taxpolis. Your monthly gross salary will be {inr(amount)} '
                f'(annual CTC {inr(amount * 12)}), with a probation period of 3 months.\n\nYour date of joining will be {fdate(l.join_on)}. Please report to our Hubballi '
                f'office at your shift start time with your original ID proofs and education certificates.\n\nPlease accept this offer before {fdate((l.expires_at or timezone.now() + timedelta(days=OFFER_DAYS)).date())}, '
                f'after which it expires.\n\nWe look forward to welcoming you to the team.')
    elif l.kind == 'appointment':
        text = (f'Dear {n},\n\nFurther to your acceptance of our offer, we are pleased to confirm your appointment as {e.designation} with effect from {fdate(e.join_date)}, '
                f'employee ID {e.emp_id}.\n\nYour monthly gross salary is {inr(e.gross_amount)}. You will follow the shift timings, attendance, break and conduct policies of the company, '
                f'including the client communication and data privacy policy.\n\nPlease sign this letter to confirm your acceptance of these terms.')
    elif l.kind == 'warning':
        end = ('Any further violation will lead to termination of your employment without further notice.' if l.level == 'Final'
               else 'Further violations may lead to stricter disciplinary action, including a final warning or termination.')
        text = (f'Dear {first},\n\nSubject: {l.level} warning\n\nThis letter is a formal {l.level.lower()} warning regarding the following:\n\n{l.reason}\n\n'
                f'This conduct is against company policy. You are expected to correct it immediately. {end}\n\nPlease acknowledge that you have received and understood this letter.')
    elif l.kind == 'appraisal':
        old = round(amount / (1 + (l.increment or 0) / 100))
        text = (f'Dear {first},\n\nWe are happy to share the outcome of the {appraisals.cycle_name(l.created_at)}. In recognition of your performance, your monthly gross salary is revised '
                f'by {l.increment}% from {inr(old)} to {inr(amount)}, effective {fdate(l.effective)}.\n\n{l.note or "Thank you for your contribution. We look forward to another great year together."}'
                f'\n\nPlease acknowledge this letter.')
    elif l.kind == 'showcause':
        text = (f'Dear {first},\n\nIt has been observed that: {l.reason}\n\nYou are required to explain in writing within 48 hours why disciplinary action should not be taken '
                f'against you. If no reply is received, the company will proceed based on the facts available.')
    else:
        text = (f'To whom it may concern,\n\nThis is to certify that {n} worked with Taxpolis as {e.designation} from {fdate(e.join_date)} to {fdate(l.last_day)}.\n\n'
                f'During this period we found {first} sincere and hardworking. {first} has been relieved of all duties and we wish them the best in their future endeavours.')
    return text.split('\n\n')


def row(l):
    return {'id': l.letter_id, 'pk': l.pk, 'kind': l.kind, 'label': LETTER_TYPES[l.kind], 'to': to_name(l), 'candidate': not l.employee,
            'to_detail': ('Candidate · ' + l.cand_email) if not l.employee else l.employee.designation, 'status': l.status, 'created_at': l.created_at,
            'sent_at': l.sent_at, 'viewed_at': l.viewed_at, 'signed_at': l.signed_at, 'expires_at': l.expires_at, 'level': l.level,
            'needs_signature': l.kind in SIGNED_TYPES, 'increment': l.increment}


def get_letter(pk):
    l = Letter.objects.select_related('employee__profile', 'created_by').filter(pk=pk).first()
    if not l:
        raise Http404
    return l


def full(l, viewer):
    return {**row(l), 'paragraphs': body(l), 'by': l.created_by.full_name if l.created_by else 'HR', 'date': (l.sent_at or l.created_at).date(),
            'is_manager': has(viewer, 'mod.hrmgr'), 'mine': bool(l.employee and l.employee.profile_id == viewer.pk)}


def deliver(l, request):
    """Email an offer to the candidate, or tell the employee a letter is waiting; for an appraisal, also put the raise into effect."""
    now = timezone.now()
    if l.kind == 'offer':
        l.expires_at = now + timedelta(days=OFFER_DAYS)
        try:
            send_mail(f'Your offer from Taxpolis', '\n\n'.join(body(l)) + '\n\nTo accept, reply to this email.', settings.DEFAULT_FROM_EMAIL, [l.cand_email], fail_silently=False)
        except Exception:
            raise ValidationError('The offer email could not be sent. Check the email settings and try again.')
    else:
        Notification.objects.create(recipient=l.employee.profile, text=f'{LETTER_TYPES[l.kind]} is waiting for you in My HR.')
        if l.kind == 'appraisal':
            e = l.employee
            e.gross = l.amount
            e.save(update_fields=['gross'])
            a = appraisals.current(e)
            a.status = 'Letter sent'
            a.save(update_fields=['status'])
    l.status, l.sent_at = 'Sent', now
    l.save()
    audit.record(request, 'hr.letter.send', f'Sent a {LETTER_TYPES[l.kind].lower()}', f'{l.letter_id} · {to_name(l)}')


class CreateSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=list(LETTER_TYPES))
    emp_id = serializers.CharField(required=False)
    cand_name = serializers.CharField(required=False, max_length=150)
    cand_email = serializers.EmailField(required=False)
    cand_designation = serializers.ChoiceField(choices=DESIGNATIONS, required=False)
    gross = serializers.IntegerField(required=False, min_value=1, max_value=10_000_000)
    join_on = serializers.DateField(required=False)
    level = serializers.ChoiceField(choices=['First', 'Second', 'Final'], required=False)
    reason = serializers.CharField(required=False, allow_blank=True, max_length=2000)
    increment = serializers.IntegerField(required=False, min_value=0, max_value=100)
    effective = serializers.DateField(required=False)
    last_day = serializers.DateField(required=False)
    note = serializers.CharField(required=False, allow_blank=True, max_length=300)
    send = serializers.BooleanField(required=False, default=False)


class LettersView(APIView):
    def get(self, request):
        require_manager(request.user)
        rows = [row(l) for l in Letter.objects.select_related('employee__profile')]
        pending = [r for r in rows if r['status'] in OPEN]
        return Response({
            'rows': rows, 'types': LETTER_TYPES,
            'kpis': {'offers_out': sum(r['kind'] == 'offer' and r['status'] in OPEN for r in rows),
                     'accepted': sum(r['kind'] == 'offer' and r['status'] == 'Accepted' for r in rows), 'declined': sum(r['kind'] == 'offer' and r['status'] == 'Declined' for r in rows),
                     'waiting_signature': sum(r['needs_signature'] for r in pending), 'not_acknowledged': sum(not r['needs_signature'] for r in pending),
                     'warnings': sum(r['kind'] == 'warning' for r in rows)},
            'employees': [{'id': e.emp_id, 'name': e.profile.full_name, 'designation': e.designation, 'gross': e.gross_amount} for e in Employee.objects.select_related('profile')],
            'designations': DESIGNATIONS,
        })

    def post(self, request):
        require_manager(request.user)
        s = CreateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        need = lambda *keys: [k for k in keys if k not in d or d[k] in ('', None)]
        kind = d['kind']
        l = Letter(kind=kind, created_by=request.user, note=d.get('note', ''))
        if kind == 'offer':
            if need('cand_name', 'cand_email', 'cand_designation', 'gross', 'join_on'):
                raise ValidationError('Add the candidate’s name, email, designation, monthly gross and joining date.')
            l.cand_name, l.cand_email, l.cand_designation = d['cand_name'].strip(), d['cand_email'], d['cand_designation']
            l.amount, l.join_on = str(d['gross']), d['join_on']
        else:
            if need('emp_id'):
                raise ValidationError('Choose an employee.')
            e = get_employee(d['emp_id'])
            l.employee = e
            if kind in ('warning', 'showcause'):
                if len((d.get('reason') or '').strip()) < 10:
                    raise ValidationError('Describe the reason in a sentence or two.')
                l.reason, l.level = d['reason'].strip(), d.get('level', 'First') if kind == 'warning' else ''
            if kind == 'appraisal':
                if d.get('increment') is None:
                    raise ValidationError('Enter the increment %.')
                l.increment, l.effective = d['increment'], d.get('effective') or timezone.localdate()
                l.amount = str(round(e.gross_amount * (1 + d['increment'] / 100) / 100) * 100)
            if kind == 'relieving':
                l.last_day = d.get('last_day') or timezone.localdate()
        l.save()
        if d['send']:
            deliver(l, request)
        else:
            audit.record(request, 'hr.letter.create', f'Drafted a {LETTER_TYPES[kind].lower()}', f'{l.letter_id} · {to_name(l)}')
        return Response(full(l, request.user), status=http.HTTP_201_CREATED)


class LetterView(APIView):
    def get(self, request, pk):
        l = get_letter(pk)
        mine = l.employee and l.employee.profile_id == request.user.pk and l.status != 'Draft'
        if not (mine or has(request.user, 'mod.hrmgr')):
            raise Http404
        if mine and not l.viewed_at:
            l.viewed_at = timezone.now()
            l.status = 'Viewed' if l.status == 'Sent' else l.status
            l.save(update_fields=['viewed_at', 'status'])
        if has(request.user, 'mod.hrmgr') or mine:
            audit.record(request, 'hr.letter.view', 'Opened an HR letter', f'{l.letter_id} · {to_name(l)}')
        return Response(full(l, request.user))


class SendLetterView(APIView):
    def post(self, request, pk):
        require_manager(request.user)
        l = get_letter(pk)
        if l.status != 'Draft':
            raise ValidationError('This letter has already been sent.')
        deliver(l, request)
        return Response(full(l, request.user))


class ResolveOfferView(APIView):
    """An offer is answered outside the system (by email or phone), so HR records the answer, or sends it again."""

    def post(self, request, pk):
        require_manager(request.user)
        l = get_letter(pk)
        if l.kind != 'offer' or l.status not in OPEN:
            raise ValidationError('Only an offer that is out can be updated this way.')
        action = request.data.get('action')
        if action == 'accepted':
            l.status, l.signed_at = 'Accepted', timezone.now()
        elif action == 'declined':
            l.status, l.signed_at = 'Declined', timezone.now()
        elif action == 'resend':
            deliver(l, request)
            return Response(full(l, request.user))
        else:
            raise ValidationError('Choose accepted, declined or resend.')
        l.save(update_fields=['status', 'signed_at'])
        audit.record(request, 'hr.letter.resolve', f'Marked an offer {action}', f'{l.letter_id} · {to_name(l)}')
        return Response(full(l, request.user))


class SignLetterView(APIView):
    def post(self, request, pk):
        l = get_letter(pk)
        if not l.employee or l.employee.profile_id != request.user.pk or l.status not in OPEN:
            raise Http404
        l.status = 'Signed' if l.kind in SIGNED_TYPES else 'Acknowledged'
        l.signed_at = timezone.now()
        if not l.viewed_at:
            l.viewed_at = l.signed_at
        l.save(update_fields=['status', 'signed_at', 'viewed_at'])
        audit.record(request, 'hr.letter.sign', f'{l.status} an HR letter', f'{l.letter_id}')
        return Response(full(l, request.user))
