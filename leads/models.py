import re

from django.db import models, transaction
from django.utils import timezone

from accounts.models import Profile

# From the prototype (reference/Taxpolis-CRM-v2_6.html: LEAD_ST).
class Status(models.TextChoices):
    NEW = 'new', 'New'
    NO_ANSWER = 'no_answer', 'No answer'
    CALLBACK = 'callback', 'Call back'
    INTERESTED = 'interested', 'Interested'
    NOT_INTERESTED = 'not_interested', 'Not interested'
    WRONG = 'wrong', 'Wrong number'
    DNC = 'dnc', 'DNC'
    CLIENT = 'client', 'Client'


class Visa(models.TextChoices):
    H1B = 'H1B', 'H1B'
    GREEN_CARD = 'Green card', 'Green card'
    OPT = 'OPT / F-1', 'OPT / F-1'
    H4_EAD = 'H4 EAD', 'H4 EAD'
    H4_L2 = 'H4 / L2', 'H4 / L2'
    NRI = 'NRI', 'NRI'
    CITIZEN = 'US citizen', 'US citizen'


US_STATES = [
    'Alabama', 'Alaska', 'Arizona', 'Arkansas', 'California', 'Colorado', 'Connecticut', 'Delaware',
    'District of Columbia', 'Florida', 'Georgia', 'Hawaii', 'Idaho', 'Illinois', 'Indiana', 'Iowa', 'Kansas',
    'Kentucky', 'Louisiana', 'Maine', 'Maryland', 'Massachusetts', 'Michigan', 'Minnesota', 'Mississippi',
    'Missouri', 'Montana', 'Nebraska', 'Nevada', 'New Hampshire', 'New Jersey', 'New Mexico', 'New York',
    'North Carolina', 'North Dakota', 'Ohio', 'Oklahoma', 'Oregon', 'Pennsylvania', 'Rhode Island',
    'South Carolina', 'South Dakota', 'Tennessee', 'Texas', 'Utah', 'Vermont', 'Virginia', 'Washington',
    'West Virginia', 'Wisconsin', 'Wyoming',
    'Other',  # Not given, or outside the US (the prototype's CSV default).
]


def phone_key(phone):
    """Last 10 digits, so '+1 (214) 555-0142' and '2145550142' match as duplicates."""
    return re.sub(r'\D', '', phone or '')[-10:]


class LeadSource(models.Model):
    """Where leads come from. Each source gives its leads an ID like MT-1000."""

    name = models.CharField(max_length=80, unique=True)
    prefix = models.CharField(max_length=6, unique=True)
    next_number = models.PositiveIntegerField(default=1000)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ['order', 'name']

    def __str__(self):
        return f'{self.name} ({self.prefix})'

    @classmethod
    def allocate_id(cls, source_id):
        """Next free lead ID for a source."""
        return cls.allocate_ids(source_id, 1)[0]

    @classmethod
    def allocate_ids(cls, source_id, count):
        """The next `count` free lead IDs for a source. Locks the row so two
        people adding leads at the same moment can never get the same ID."""
        with transaction.atomic():
            source = cls.objects.select_for_update().get(pk=source_id)
            taken = set(Lead.objects.filter(lead_id__startswith=f'{source.prefix}-').values_list('lead_id', flat=True))
            ids = []
            while len(ids) < count:
                lead_id = f'{source.prefix}-{source.next_number}'
                source.next_number += 1
                if lead_id not in taken:
                    ids.append(lead_id)
            source.save(update_fields=['next_number'])
        return ids


class Lead(models.Model):
    lead_id = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=150)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=30)
    # Normalised copies for the duplicate check (phone: last 10 digits; email: lowercase).
    phone_key = models.CharField(max_length=10, db_index=True, editable=False)
    email_key = models.CharField(max_length=254, db_index=True, blank=True, editable=False)
    # Another number and email the client gave us (set by Owner, or by roles allowed on the Roles screen).
    alt_phone = models.CharField(max_length=30, blank=True)
    alt_phone_key = models.CharField(max_length=10, db_index=True, blank=True, editable=False)
    alt_email = models.EmailField(blank=True)
    alt_email_key = models.CharField(max_length=254, db_index=True, blank=True, editable=False)
    visa = models.CharField(max_length=20, choices=Visa.choices, default=Visa.H1B)
    state = models.CharField(max_length=40, choices=[(s, s) for s in US_STATES], default='Texas')
    old_file_nos = models.TextField(blank=True)  # the client's earlier file numbers (TP-0359…) from an upload, comma separated
    import_details = models.JSONField(default=list, blank=True)  # the upload's other columns, [[heading, value], …] (never SSN, bank or salary)
    source = models.ForeignKey(LeadSource, on_delete=models.PROTECT, related_name='leads')
    owner = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL,
                              related_name='leads', help_text='The agent this lead is assigned to.')
    # Helps on the lead and is named with the agent (the prototype's owner2).
    # Like the prototype, this is a label only: it gives no extra access.
    second_agent = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.NEW, db_index=True)
    callback_at = models.DateTimeField(null=True, blank=True)
    consent_call = models.BooleanField(default=True)
    consent_whatsapp = models.BooleanField(default=True)
    consent_sms = models.BooleanField(default=True)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    last_touch_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-last_touch_at']

    def __str__(self):
        return f'{self.lead_id} {self.name}'

    def save(self, *args, **kwargs):
        self.phone_key = phone_key(self.phone)
        self.email_key = (self.email or '').strip().lower()
        self.alt_phone_key = phone_key(self.alt_phone)
        self.alt_email_key = (self.alt_email or '').strip().lower()
        if not self.lead_id:
            self.lead_id = LeadSource.allocate_id(self.source_id)
        super().save(*args, **kwargs)


class LeadEvent(models.Model):
    """One line of a lead's activity history ("Assigned to Anita K.", a remark …)."""

    class Kind(models.TextChoices):
        CREATED = 'created', 'Created'
        ASSIGNED = 'assigned', 'Assigned'
        ID_CHANGED = 'id_changed', 'Lead ID changed'
        STATUS = 'status', 'Status changed'
        EDITED = 'edited', 'Details edited'
        REMARK = 'remark', 'Remark'
        NOTIFY = 'notify', 'Agent notified'

    lead = models.ForeignKey(Lead, on_delete=models.CASCADE, related_name='events')
    kind = models.CharField(max_length=20, choices=Kind.choices)
    text = models.TextField()
    by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-at', '-id']

    def __str__(self):
        return f'{self.lead.lead_id}: {self.text}'


class LeadCall(models.Model):
    """One call an agent made to a lead, logged from the Dialer."""

    lead = models.ForeignKey(Lead, on_delete=models.CASCADE, related_name='calls')
    by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    outcome = models.CharField(max_length=20, choices=Status.choices)
    minutes = models.PositiveSmallIntegerField(default=0)
    notes = models.CharField(max_length=1000, blank=True)
    at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ['-at', '-id']

    def get_outcome_label(self):
        return self.get_outcome_display()
