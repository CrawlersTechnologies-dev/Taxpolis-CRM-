from django.db import models
from django.utils import timezone

from accounts.models import Profile

CHANNELS = {'email': 'Email', 'whatsapp': 'WhatsApp', 'sms': 'SMS'}
CATEGORIES = ['Introduction', 'Follow-up', 'Documents', 'Invoice & payment', 'E-signature', 'Reminder', 'Support']
# Teams a template can be made for (their Profile roles), as on the prototype's Templates screen.
TEAMS = {'caller': 'Agents', 'support': 'Support', 'process': 'Process', 'billing': 'Billing'}
# {{name}} values a message can use; filled in when it is sent.
PLACEHOLDERS = ['first_name', 'full_name', 'agent_name', 'sender_name', 'doc_link', 'invoice_amount', 'tax_year', 'company', 'estimate']  # estimate: the estimate tables (Send estimate)


class MessageTemplate(models.Model):
    """A reusable email, WhatsApp or SMS message, and which teams may use it."""

    class Status(models.TextChoices):
        ACTIVE = 'active', 'Active'
        DRAFT = 'draft', 'Draft'

    class Approval(models.TextChoices):
        PENDING = 'pending', 'Awaiting WhatsApp approval'
        APPROVED = 'approved', 'Approved'
        REJECTED = 'rejected', 'Rejected by WhatsApp'

    name = models.CharField(max_length=120)
    channel = models.CharField(max_length=10, choices=list(CHANNELS.items()))
    category = models.CharField(max_length=30)
    teams = models.JSONField(default=list)
    subject = models.CharField(max_length=200, blank=True)
    body = models.TextField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE, db_index=True)
    # WhatsApp only: Meta must approve a template before it can be sent.
    approval = models.CharField(max_length=10, choices=Approval.choices, null=True, blank=True)
    # Set for WhatsApp templates fetched from Invytra ("name|language"). Their words and approval come from there, not from this screen.
    provider_key = models.CharField(max_length=160, blank=True, db_index=True)
    uses = models.PositiveIntegerField(default=0)
    created_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-updated_at', '-id']

    @property
    def code(self):
        return f'TPL-{self.pk}'

    def __str__(self):
        return self.name


class Article(models.Model):
    """A Knowledge-base answer that Support can read, search and paste into a reply."""

    title = models.CharField(max_length=200)
    body = models.TextField()
    hindi = models.BooleanField(default=False)  # also available in Hindi
    body_hi = models.TextField(blank=True)  # the answer in Hindi
    category = models.CharField(max_length=30, default='General')  # one of ARTICLE_CATEGORIES
    uses = models.PositiveIntegerField(default=0)
    created_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-uses', 'title']

    def __str__(self):
        return self.title


class ClientMessage(models.Model):
    """One email, WhatsApp or SMS between Taxpolis and a client, kept on the client's timeline."""

    class Direction(models.TextChoices):
        OUT = 'out', 'Sent'
        IN = 'in', 'Received'

    class Delivery(models.TextChoices):
        SENT = 'sent', 'Sent'
        FAILED = 'failed', 'Not delivered'
        RETRYING = 'retrying', 'Trying again'
        RECEIVED = 'received', 'Received'

    lead = models.ForeignKey('leads.Lead', on_delete=models.CASCADE, related_name='messages')
    channel = models.CharField(max_length=10, choices=list(CHANNELS.items()))
    direction = models.CharField(max_length=3, choices=Direction.choices)
    subject = models.CharField(max_length=200, blank=True)
    body = models.TextField()
    by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    template_name = models.CharField(max_length=120, blank=True)
    sent_to = models.CharField(max_length=5, default='main')  # main, alt or both: which of the client's addresses it went to
    delivery = models.CharField(max_length=10, choices=Delivery.choices, default=Delivery.SENT)
    error = models.CharField(max_length=300, blank=True)
    seen = models.BooleanField(default=True)  # received messages start unseen until staff open the conversation
    number = models.CharField(max_length=20, blank=True)  # the business WhatsApp number it came in on or went out from (digits)
    external_id = models.CharField(max_length=200, null=True, blank=True, unique=True)  # the provider's id, so a retry isn't saved twice
    at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ['at', 'id']
        indexes = [models.Index(fields=['lead', 'at'])]


class WhatsAppNumber(models.Model):
    """One of the business WhatsApp numbers in Invytra, and which teams send from it (and so see the replies written to it).
    No rows = the old behaviour (Invytra's default number, everyone sees everything). One number may be the default for teams not named on any number."""

    phone = models.CharField(max_length=20, unique=True)  # digits with country code, as Invytra writes it
    invytra_id = models.CharField(max_length=60, blank=True)
    label = models.CharField(max_length=60, blank=True)
    teams = models.JSONField(default=list, blank=True)  # role keys that send from this number, e.g. ['billing']
    is_default = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['id']


class StrayMessage(models.Model):
    """A WhatsApp message from a number that matches no lead. Staff link the number to a lead, which moves these
    messages onto that lead's timeline."""

    phone = models.CharField(max_length=30)  # digits as WhatsApp sends them, e.g. 16505551234
    phone_key = models.CharField(max_length=10, db_index=True)  # last 10 digits, like Lead.phone_key
    profile_name = models.CharField(max_length=150, blank=True)  # the name on their WhatsApp profile
    body = models.TextField()
    at = models.DateTimeField(default=timezone.now, db_index=True)
    seen = models.BooleanField(default=False)
    number = models.CharField(max_length=20, blank=True)  # the business number it was written to
    external_id = models.CharField(max_length=200, null=True, blank=True, unique=True)

    class Meta:
        ordering = ['at', 'id']


class AgentMailbox(models.Model):
    """A staff member's own email account (for example an agent's Gmail). When it is connected, the emails they send to clients from the
    CRM go out from this address instead of the company one, so the client sees and replies to the agent. The password (an app password)
    is stored encrypted and never sent to the browser."""

    class Security(models.TextChoices):
        TLS = 'tls', 'STARTTLS (port 587)'
        SSL = 'ssl', 'SSL (port 465)'

    profile = models.OneToOneField(Profile, on_delete=models.CASCADE, related_name='mailbox')
    email = models.EmailField()
    name = models.CharField(max_length=120, blank=True)  # the sender name the client sees, e.g. "Jay · Taxpolis"
    host = models.CharField(max_length=200)
    port = models.PositiveIntegerField(default=587)
    security = models.CharField(max_length=3, choices=Security.choices, default=Security.TLS)
    username = models.CharField(max_length=200)
    password = models.TextField()  # encrypted with securedata.crypto (FIELD_ENCRYPTION_KEYS)
    verified_at = models.DateTimeField(null=True, blank=True)  # the last time the mail server accepted the sign-in
    last_error = models.CharField(max_length=300, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f'{self.profile} · {self.email}'
