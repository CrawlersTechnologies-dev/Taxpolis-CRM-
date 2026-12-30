from datetime import timedelta

from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Role
from cases.models import Case, CaseReview, CaseStatus
from leads.models import Lead, Status

from .models import Notification, Task

OPEN_LEAD = [Status.NEW, Status.NO_ANSWER, Status.CALLBACK, Status.INTERESTED]


def my_tasks(profile):
    """Tasks given to this person, or to their whole role with nobody named."""
    return Task.objects.filter(Q(assignee=profile) | Q(assignee__isnull=True, role=profile.role))


CASE_FIRST = (Role.PROCESS, Role.BILLING, Role.SUPPORT)
NO_LEAD_PAGES = (Role.CPA, Role.HR)  # these roles cannot open a lead page: their tasks and updates open the client's case instead


def link_of(obj, profile=None):
    """Where a task or notification opens, as an app address like "lead/MT-1000" (or "case/TX-4101" for a role that cannot open leads)."""
    if not obj.lead_id:
        return None
    if profile is not None and profile.role in NO_LEAD_PAGES:
        case = Case.objects.filter(lead_id=obj.lead_id).values_list('case_id', flat=True).first()
        return f'case/{case}' if case else None
    if profile is not None and profile.role in CASE_FIRST:  # these teams work the client's case once there is one
        case = Case.objects.filter(lead_id=obj.lead_id).values_list('case_id', flat=True).first()
        if case:
            return f'case/{case}'
    return f'lead/{obj.lead.lead_id}'


def task_json(t, profile=None):
    return {'id': t.id, 'title': t.title, 'done': t.done, 'due_at': t.due_at, 'link': link_of(t, profile)}


def notification_json(n, profile=None):
    return {'id': n.id, 'text': n.text, 'at': n.created_at, 'read': n.read_at is not None, 'link': n.target or link_of(n, profile)}


def summary_cards(profile):
    """The four cards at the top of My work, per role (the prototype's home KPIs)."""
    if profile.role == Role.CALLER:
        mine = Lead.objects.filter(owner=profile)
        my_cases = Case.objects.filter(agent=profile)
        return [
            ['My open leads', mine.filter(status__in=OPEN_LEAD).count()],
            ['Callbacks due', mine.filter(status=Status.CALLBACK).count()],
            ['Awaiting documents', my_cases.filter(status=CaseStatus.LINK_SHARED).count()],
            ['Returned to me', my_cases.filter(status=CaseStatus.RETURNED).count()],
        ]
    if profile.role == Role.PROCESS:
        all_cases = Case.objects.all()
        week_ago = timezone.now() - timedelta(days=7)
        return [
            ['To review', all_cases.filter(status=CaseStatus.SUBMITTED).count()],
            ['Resubmissions', all_cases.filter(status=CaseStatus.SUBMITTED, round__gt=1).count()],
            ['Returned (waiting)', all_cases.filter(status__in=[CaseStatus.RETURNED, CaseStatus.RESUBMISSION]).count()],
            ['Approved this week', CaseReview.objects.filter(result='approved', at__gte=week_ago).count()],
        ]
    return {
        Role.CPA: _cpa_cards, Role.BILLING: _billing_cards, Role.SUPPORT: _support_cards, Role.HR: _hr_cards,
    }.get(profile.role, lambda p: [])(profile)


def _cpa_cards(me):
    mine = Case.objects
    return [['To quote', mine.filter(status=CaseStatus.CPA_REVIEW, review_cpa=me).count()],
            ['Filing work', mine.filter(status=CaseStatus.IN_PROGRESS, exec_cpa=me).count()],
            ['Ready to close', mine.filter(status=CaseStatus.VERIFIED, exec_cpa=me).count()],
            ['Closed', mine.filter(status=CaseStatus.CLOSED, exec_cpa=me).count()]]


def _billing_cards(me):
    from .badges import _referral_earned
    return [['Invoices to review', Case.objects.filter(status=CaseStatus.BILLING).count()],
            ['Awaiting payment', Case.objects.filter(status=CaseStatus.INVOICED).count()],
            ['Payments to confirm', Case.objects.filter(status=CaseStatus.PAID).count()],
            ['Referral rewards due', _referral_earned()]]


def _support_cards(me):
    from esign.models import SignatureRequest
    from messaging.models import ClientMessage, StrayMessage
    from tickets.models import Ticket
    waiting = Case.objects.filter(status=CaseStatus.ESIGN)
    signed = SignatureRequest.Status.SIGNED
    return [['Signatures pending', waiting.exclude(signature__status=signed).count()],
            ['Signed · verify', waiting.filter(signature__status=signed).count()],
            ['Open tickets', Ticket.objects.filter(status=Ticket.Status.OPEN).count()],
            ['Unread chats', StrayMessage.objects.filter(seen=False).count() + ClientMessage.objects.filter(channel='whatsapp', direction='in', seen=False).count()]]


def _hr_cards(me):
    from hr import calc
    from hr.models import Employee, LeaveRequest
    now = timezone.now()
    people = list(Employee.objects.select_related('profile'))
    live = calc.live_statuses(people, now)
    states = [live[e.pk][0] for e in people]
    return [['Pending leave', LeaveRequest.objects.filter(status='pending').count()], ['Absent today', states.count('absent')],
            ['On break', states.count('break')], ['Online', states.count('online') + states.count('late')]]


class HomeView(APIView):
    """Everything on My work: summary cards, tasks and updates."""

    def get(self, request):
        me = request.user
        tasks = my_tasks(me).select_related('lead').order_by('done', 'due_at')[:30]
        updates = me.notifications.select_related('lead')[:8]
        return Response({
            'cards': summary_cards(me),
            'open_tasks': my_tasks(me).filter(done=False).count(),
            'tasks': [task_json(t, me) for t in tasks],
            'updates': [notification_json(n, me) for n in updates],
        })


class TaskToggleView(APIView):
    """Tick a task done, or untick it."""

    def post(self, request, task_id):
        task = get_object_or_404(my_tasks(request.user), pk=task_id)
        task.done = not task.done
        task.done_at = timezone.now() if task.done else None
        task.save(update_fields=['done', 'done_at'])
        return Response(task_json(task, request.user))


class NotificationsView(APIView):
    """GET: the bell's latest notifications and unread count. POST: mark all read."""

    def get(self, request):
        items = request.user.notifications.select_related('lead')[:8]
        return Response({'items': [notification_json(n, request.user) for n in items],
                         'unread': request.user.notifications.filter(read_at__isnull=True).count()})

    def post(self, request):
        """Mark one update read (`id`) or, with no id, all of them."""
        qs = request.user.notifications.filter(read_at__isnull=True)
        nid = request.data.get('id')
        if nid is not None:
            qs = qs.filter(pk=nid) if str(nid).isdigit() else qs.none()
        qs.update(read_at=timezone.now())
        return Response({'unread': request.user.notifications.filter(read_at__isnull=True).count()})


class AllNotificationsView(APIView):
    """GET: every update this person has had, newest first, 25 at a time (`page`), optionally only the unread ones (`filter=unread`)
    or those matching `q`. Nothing is marked read here: POST /work/notifications does that."""

    PAGE = 25

    def get(self, request):
        qs = request.user.notifications.select_related('lead')
        if request.query_params.get('filter') == 'unread':
            qs = qs.filter(read_at__isnull=True)
        q = request.query_params.get('q', '').strip()[:60]
        if q:
            qs = qs.filter(text__icontains=q)
        try:
            page = max(1, int(request.query_params.get('page', 1)))
        except ValueError:
            page = 1
        total = qs.count()
        start = (page - 1) * self.PAGE
        return Response({'items': [notification_json(n, request.user) for n in qs[start:start + self.PAGE]], 'total': total, 'page': page,
                         'pages': max(1, -(-total // self.PAGE)), 'unread': request.user.notifications.filter(read_at__isnull=True).count()})


# A lead whose case is past "document link shared" has moved to Cases: the Leads screen hides it (leads/views.py MOVED), so its badge must not count it.
MOVED_TO_CASES = Q(case__isnull=False) & ~Q(case__status='link_shared')


INHOUSE_TARGET = 'inhouse'  # the bell items about in-house tickets open the In-house tickets screen


class BadgesView(APIView):
    """The small red counters next to sidebar items and tabs (the prototype's badge())."""

    def get(self, request):
        me = request.user
        badges = {'home': [my_tasks(me).filter(done=False).count(), '']}
        if me.role == Role.OWNER:
            badges['leads'] = [Lead.objects.filter(owner__isnull=True).exclude(MOVED_TO_CASES).count(), 'red']
            from portal.models import Signup
            badges['signups'] = [Signup.objects.filter(seen=False).count(), 'red']
            submitted = Case.objects.filter(status=CaseStatus.SUBMITTED).count()
            if submitted:
                badges['cases'] = [submitted, 'red']
                badges['review'] = [submitted, 'red']
        elif me.role == Role.PROCESS:
            submitted = Case.objects.filter(status=CaseStatus.SUBMITTED).count()
            if submitted:
                badges['review'] = [submitted, 'red']
        elif me.role == Role.CALLER:
            mine = Lead.objects.filter(owner=me)
            # Every lead still New (just assigned, not called yet) and every Interested lead, so a new assignment shows at once.
            badges['leads'] = [mine.filter(status__in=(Status.INTERESTED, Status.NEW)).exclude(MOVED_TO_CASES).count(), 'red']
            badges['dialer'] = [mine.filter(status=Status.CALLBACK,
                                            callback_at__lt=timezone.now() + timedelta(hours=1)).count(), 'red']
            returned_cases = Case.objects.filter(agent=me, status=CaseStatus.RETURNED).count()
            if returned_cases:
                badges['cases'] = [returned_cases, 'red']
        if me.role in ('owner', 'caller', 'process', 'cpa', 'billing', 'support'):
            from inhouse.models import InhouseTicket
            from inhouse.services import escalate_overdue
            escalate_overdue()
            todo = InhouseTicket.objects.exclude(status='resolved').filter(Q(owner=me) | Q(owner__isnull=True, team=me.role))
            late = todo.filter(due_at__lt=timezone.now()).count()
            # Plus news on tickets this person raised or works (resolved, replied, assigned) they haven't seen yet.
            news = me.notifications.filter(read_at__isnull=True, target=INHOUSE_TARGET).count()
            badges['inhouse'] = [todo.count() + news, 'red' if late or news else '']
        from chat import services as chat
        unread_chats = chat.unread_total(me)
        if unread_chats:
            badges['chat'] = [unread_chats, 'red']
        from .badges import more_badges
        for key, value in more_badges(me).items():
            badges.setdefault(key, value)  # the counters above keep their own rules
        # Only counters above zero are shown.
        return Response({k: v for k, v in badges.items() if v[0]})
