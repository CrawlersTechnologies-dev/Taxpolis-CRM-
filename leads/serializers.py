import re
from datetime import timedelta

from django.utils import timezone
from rest_framework import serializers

from accounts.models import Profile, Role

from .models import Lead, LeadEvent, LeadSource, Status
from .permissions import ROW_ACTIONS, actions_for, can_see_source

# Statuses a person can pick. "Client" is set when a case starts (Phase D).
SETTABLE_STATUSES = [s for s in Status if s != Status.CLIENT]


from accounts import phones

from . import contacts


def person(profile):
    return {'id': profile.id, 'name': profile.full_name} if profile else None


def untouched(lead, now=None):
    """The prototype's red "untouched 24h" tag: assigned, still New, no activity for a day."""
    return (lead.status == Status.NEW and lead.owner_id is not None
            and (now or timezone.now()) - lead.last_touch_at > timedelta(hours=24))

class LeadListSerializer(serializers.ModelSerializer):
    status_label = serializers.CharField(source='get_status_display')
    phone = serializers.SerializerMethodField()
    owner = serializers.SerializerMethodField()
    source = serializers.SerializerMethodField()
    remarks = serializers.SerializerMethodField()
    untouched = serializers.SerializerMethodField()
    can = serializers.SerializerMethodField()
    waiting_approval = serializers.SerializerMethodField()

    def get_waiting_approval(self, obj):
        from .permissions import waiting_approval
        return waiting_approval(obj)

    class Meta:
        model = Lead
        fields = ['waiting_approval', 'lead_id', 'old_file_nos', 'name', 'visa', 'state', 'phone', 'status', 'status_label', 'owner', 'source', 'remarks',
                  'created_at', 'last_touch_at', 'untouched', 'can']

    def get_can(self, lead):
        # The buttons on this row (status picker, call, document link, send to Process).
        return actions_for(self.context['request'].user, lead, ROW_ACTIONS)

    def get_phone(self, lead):
        return phones.shown(lead.phone)

    def get_owner(self, lead):
        return person(lead.owner)

    def get_source(self, lead):
        return {'prefix': lead.source.prefix, 'name': lead.source.name} if can_see_source(self.context['request'].user) else None

    def get_remarks(self, lead):
        text = getattr(lead, 'latest_remark', None) or lead.notes
        return (text or '')[:160]

    def get_untouched(self, lead):
        return untouched(lead)


class LeadEventSerializer(serializers.ModelSerializer):
    by = serializers.SerializerMethodField()

    class Meta:
        model = LeadEvent
        fields = ['at', 'kind', 'text', 'by']

    def get_by(self, event):
        if not event.by:
            return None
        return {'name': event.by.full_name, 'role_label': event.by.get_role_display()}


class LeadDetailSerializer(LeadListSerializer):
    events = LeadEventSerializer(many=True)
    created_by = serializers.SerializerMethodField()
    second_agent = serializers.SerializerMethodField()
    mine = serializers.SerializerMethodField()
    case = serializers.SerializerMethodField()
    alt_phone = serializers.SerializerMethodField()
    previous_agents = serializers.SerializerMethodField()
    prev_year = serializers.SerializerMethodField()
    import_details = serializers.SerializerMethodField()
    signup_answers = serializers.SerializerMethodField()

    class Meta(LeadListSerializer.Meta):
        fields = LeadListSerializer.Meta.fields + [
            'previous_agents', 'prev_year', 'email', 'alt_phone', 'alt_email', 'notes', 'callback_at', 'consent_call', 'consent_whatsapp', 'consent_sms',
            'created_by', 'second_agent', 'events', 'mine', 'case', 'import_details', 'signup_answers',
        ]

    def get_signup_answers(self, lead):
        # What the client told us in the step-by-step sign-up, so the agent knows before calling.
        from portal.models import Signup
        from portal.onboarding import readable
        if not phones.may_see_signup_answers(phones.viewer()):  # the Owner chose: this team gets only the regular details
            return []
        su = Signup.objects.filter(lead=lead).only('answers', 'feedback').first()
        return readable(su.answers, su.feedback) if su else []

    def get_import_details(self, lead):
        # A number in an uploaded column follows the same hiding rule as the lead's own phone.
        return [[h, phones.shown(v) if re.search(r'phone|mobile|whats|cell|contact|\btel', h, re.I) else v] for h, v in (lead.import_details or [])]

    def get_alt_phone(self, lead):
        return phones.shown(lead.alt_phone)  # hidden or cut to the last four like the main number

    def get_case(self, lead):
        """The case this lead became, if any: the page offers "Share link again" while documents are still being collected."""
        case = getattr(lead, 'case', None)
        if not case:
            return None
        docs = list(case.docs.values_list('status', flat=True))
        return {'id': case.case_id, 'file_no': case.file_no or '', 'old_file_nos': [x.strip() for x in (case.old_file_nos or '').split(',') if x.strip()], 'status': case.status, 'collecting': case.status in ('link_shared', 'resubmission'),
                'docs_total': len(docs), 'docs_uploaded': sum(1 for s in docs if s != 'missing')}

    def get_previous_agents(self, lead):
        """Agents who had this lead before the current one, oldest first (from the assignment history)."""
        names = []
        for e in lead.events.all():
            if e.kind == 'assigned':
                m = re.search(r'\(was (.+)\)$', e.text)
                if m and m.group(1) not in names and (not lead.owner or m.group(1) != lead.owner.full_name):
                    names.append(m.group(1))
        return names

    def get_prev_year(self, lead):
        from cases.filetypes import previous_year
        from cases.models import current_tax_year
        case = getattr(lead, 'case', None)
        return previous_year(lead, case.tax_year if case else current_tax_year())

    def get_created_by(self, lead):
        return person(lead.created_by)

    def get_second_agent(self, lead):
        return person(lead.second_agent)

    def get_mine(self, lead):
        """The owner, or the agent the lead is assigned to: the person who works it."""
        me = self.context['request'].user
        return me.role == 'owner' or lead.owner_id == me.id

    def get_can(self, lead):
        return actions_for(self.context['request'].user, lead)

    def get_can(self, lead):
        return actions_for(self.context['request'].user, lead)


class AgentField(serializers.PrimaryKeyRelatedField):
    """An active agent, by their profile id."""

    def get_queryset(self):
        return Profile.objects.filter(role=Role.CALLER).exclude(status=Profile.Status.DEACTIVATED)


class LeadWriteSerializer(serializers.ModelSerializer):
    source = serializers.SlugRelatedField(slug_field='prefix', queryset=LeadSource.objects.all())
    owner = AgentField(required=False, allow_null=True)

    class Meta:
        model = Lead
        fields = ['name', 'email', 'phone', 'alt_phone', 'alt_email', 'visa', 'state', 'source', 'notes',
                  'consent_call', 'consent_whatsapp', 'consent_sms', 'owner']
        extra_kwargs = {'alt_phone': {'required': False, 'allow_blank': True}, 'alt_email': {'required': False, 'allow_blank': True}}

    def validate_name(self, value):
        value = value.strip()
        if len(value) < 2:
            raise serializers.ValidationError('Enter the full name.')
        return value

    def validate_phone(self, value):
        if len(''.join(c for c in value if c.isdigit())) < 10:
            raise serializers.ValidationError('Enter a phone number with at least 10 digits.')
        return value.strip()

    def validate(self, data):
        inst = self.instance
        if 'alt_phone' in data or 'alt_email' in data:
            try:
                data['alt_phone'], data['alt_email'] = contacts.clean_alt(
                    data.get('alt_phone', inst.alt_phone if inst else ''), data.get('alt_email', inst.alt_email if inst else ''),
                    data.get('phone', inst.phone if inst else ''), data.get('email', inst.email if inst else ''))
            except contacts.AltProblem as err:
                raise serializers.ValidationError({err.field: err.message})
        return data


class LeadEditSerializer(LeadWriteSerializer):
    """Editing details. The agent is changed through assigning, not here."""

    class Meta(LeadWriteSerializer.Meta):
        fields = [f for f in LeadWriteSerializer.Meta.fields if f != 'owner']


class StatusSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=[(s.value, s.label) for s in SETTABLE_STATUSES])
    callback_at = serializers.DateTimeField(required=False, allow_null=True)
    # Optional reason, e.g. "Asked to call after work" or why the lead is DNC.
    note = serializers.CharField(required=False, allow_blank=True, max_length=300, trim_whitespace=True)

    def validate(self, data):
        if data['status'] == Status.CALLBACK and not data.get('callback_at'):
            raise serializers.ValidationError({'callback_at': 'Pick when to call back.'})
        return data


class AssignSerializer(serializers.Serializer):
    lead_ids = serializers.ListField(child=serializers.CharField(), min_length=1, max_length=10000)
    agent = AgentField()


class SecondAgentSerializer(serializers.Serializer):
    agent = AgentField(allow_null=True)


class LeadIdSerializer(serializers.Serializer):
    lead_id = serializers.RegexField(r'^[A-Za-z]{1,6}-\d{1,7}$', max_length=20, error_messages={
        'invalid': 'Use a prefix and number, e.g. MT-1024.'})

    def validate_lead_id(self, value):
        value = value.strip().upper()
        if Lead.objects.filter(lead_id=value).exists():
            raise serializers.ValidationError(f'{value} is already used by another lead.')
        return value


class TextSerializer(serializers.Serializer):
    text = serializers.CharField(max_length=1000, trim_whitespace=True)
