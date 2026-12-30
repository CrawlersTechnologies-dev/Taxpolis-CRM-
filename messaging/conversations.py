"""Client conversations: who may read a client's messages, and the rules for sending one.

Rules, all checked here on the server (the screen only shows what is allowed):
- the sender's role must be allowed to message clients, on that channel (Roles & permissions screen);
- never to a lead who asked not to be contacted, and never without that channel's consent;
- the channel must really be connected (today only email is);
- no SSNs or account numbers, and no unfilled {{placeholders}};
- every send is audit-logged, without the message text.
"""
import re
import uuid

from django.conf import settings
from django.db import transaction
from django.core.mail import EmailMultiAlternatives
from rest_framework.exceptions import PermissionDenied, ValidationError

from accounts.models import Role
from accounts.roleperms import has
from audit import core as audit
from leads.permissions import can, channels_of, visible_leads
from securedata.scan import sensitive_kind

from . import services, whatsapp_retry
from .models import CHANNELS, ClientMessage, MessageTemplate

_TOKEN = re.compile(r'\{\{\s*(\w+)\s*\}\}')


def can_read(profile, lead):
    """Open a client's conversation: the Communication module, for a lead this person may see."""
    return has(profile, 'mod.comms') and visible_leads(profile, type(lead).objects.filter(pk=lead.pk)).exists()


def allowed_channels(profile):
    """Channel keys this role may use with clients."""
    if profile.role == Role.OWNER:
        return list(CHANNELS)
    allowed = {name.lower() for name in channels_of(profile)}
    return [key for key in CHANNELS if key in allowed]


def channel_block(profile, lead, channel, status=None, to=None):
    """Why this channel can't be used for this client right now, or '' if it can."""
    status = status or services.channel_status()
    if channel not in allowed_channels(profile):
        return 'Your role can’t use this channel'
    if not status[channel]['connected']:
        return 'Not connected'
    if channel == 'email':
        have = {'main': lead.email, 'alt': lead.alt_email, 'both': lead.email and lead.alt_email}.get(to or '', lead.email or lead.alt_email)
        if not have:
            return 'No alternate email address' if to in ('alt', 'both') else 'No email address'
    if channel in ('whatsapp', 'sms') and to in ('alt', 'both') and not lead.alt_phone:
        return 'No alternate number'
    if channel == 'whatsapp' and not lead.consent_whatsapp:
        return 'No WhatsApp consent'
    if channel == 'sms' and not lead.consent_sms:
        return 'No SMS consent (the client replied STOP or has not agreed)'
    return ''


def variables_for(profile, lead):
    """Values for {{placeholders}} we can fill. Document links and invoice amounts arrive with their own screens."""
    try:
        year = lead.case.tax_year
    except Exception:
        from cases.models import current_tax_year
        year = current_tax_year()
    return {
        'first_name': (lead.name.split() or [''])[0], 'full_name': lead.name, 'agent_name': lead.owner.full_name if lead.owner else '',
        'sender_name': profile.full_name, 'tax_year': str(year), 'company': 'Taxpolis',
    }


def deliver_email(lead, subject, body, to='main', html=None, sender=None, attachments=None):
    """Send one email to the main address, the alternate one or both. Raises if it can't be delivered.
    With `html` the email carries a formatted version too (built on the server, never taken from the browser); `body` stays the plain one.
    When `sender` (the staff member sending) has connected their own email (My email), it goes out from that address; otherwise from the company account."""
    from . import mailboxes
    addresses = {'main': [lead.email], 'alt': [lead.alt_email], 'both': [lead.email, lead.alt_email]}[to]
    own = mailboxes.sender_for(sender)  # raises MailboxProblem (a plain reason) when the saved account can't be used
    connection, from_email = own if own else (None, settings.DEFAULT_FROM_EMAIL)
    mail = EmailMultiAlternatives(subject=subject, body=body, from_email=from_email, to=[a for a in addresses if a], connection=connection)
    if html:
        mail.attach_alternative(html, 'text/html')
    for name, data, mime in attachments or ():  # files the server read itself (the CPA's estimate files), never from the browser
        mail.attach(name, data, mime)
    try:
        mail.send(fail_silently=False)
    except Exception as error:
        if own:  # the agent's own account refused: say why, so they can fix it in My email
            raise mailboxes.MailboxProblem('Your connected email could not send this: ' + mailboxes.mark_failed(sender, error) + ' Fix it in My email (account menu).')
        raise


def deliver_sms(lead, body, to='main'):
    """Send the text to the main number, the alternate one or both through the phone provider (Twilio, or its simulator).
    Returns the provider's message id. Raises if it can't be delivered."""
    from telephony import provider
    numbers = {'main': [lead.phone], 'alt': [lead.alt_phone], 'both': [lead.phone, lead.alt_phone]}[to]
    ids = [provider.send_sms(n, body)['sid'] for n in numbers if n]
    return ','.join(ids)[:200]


def deliver_whatsapp(lead, body, template=None, to='main', from_number=None, key=None):
    """Send the WhatsApp message through Invytra (an approved template, or free text inside the 24-hour window).
    Returns WhatsApp's message id. Raises if it can't be delivered."""
    from . import whatsapp_send
    return whatsapp_send.deliver(lead, body, template, to, from_number=from_number or None, key=key)


def about(lead, channel):
    return f'{lead.lead_id} · {lead.name} · {CHANNELS[channel]}'


def send(request, by, lead, channel, subject, body, template_id=None, to='main', html=None, attachments=None):
    if not can(by, 'message', lead):
        raise PermissionDenied('You can’t message this client.')
    if channel not in CHANNELS:
        raise ValidationError('Choose a channel.')
    if to not in ('main', 'alt', 'both'):
        raise ValidationError('Choose main, alternate or both.')
    reason = channel_block(by, lead, channel, to=to)
    if reason:
        raise ValidationError(f'{CHANNELS[channel]} isn’t available for this client: {reason.lower()}.')
    subject, body = (subject or '').strip(), (body or '').strip()
    if not body:
        raise ValidationError('Write a message or pick a template.')
    if channel == 'email' and not subject:
        raise ValidationError('Add a subject.')
    if channel != 'email':
        subject = ''
    left = sorted({m for m in _TOKEN.findall(subject + ' ' + body)})
    if left:
        raise ValidationError('Fill in the placeholders before sending: ' + ', '.join('{{' + m + '}}' for m in left))
    kind = sensitive_kind(subject + ' ' + body)
    if kind:
        raise ValidationError(f'The message seems to contain a {kind}. Remove it: never send SSNs or account numbers.')

    template = None
    if template_id:
        code = str(template_id).upper().removeprefix('TPL-')
        template = next((t for t in services.visible_templates(by, MessageTemplate.objects.filter(pk=code if code.isdigit() else 0))), None)
        if not template or template.channel != channel or template.status != 'active' \
                or (channel == 'whatsapp' and template.approval != 'approved'):
            raise ValidationError('That template can’t be used here.')

    message = ClientMessage(lead=lead, channel=channel, direction='out', subject=subject, body=body, by=by,
                            template_name=template.name if template else '', sent_to=to)
    retry = failure = None
    try:
        if channel == 'email':
            deliver_email(lead, subject, body, to, html=html, sender=by, attachments=attachments)
        elif channel == 'sms':
            message.external_id = deliver_sms(lead, body, to)
        elif channel == 'whatsapp':
            from . import numbers
            # a template goes from the sender's team number; a free-text reply from the number the client last wrote to
            message.number = (numbers.sending_for(by) if template else numbers.reply_number(lead, by))
            key, number = f'tp-{uuid.uuid4().hex}', message.number
            retry = lambda: deliver_whatsapp(lead, body, template, to, from_number=number, key=key)  # the same key every time
            message.external_id = retry()
    except Exception as error:  # the mail server or phone provider refused or couldn't be reached
        failure = error
        message.delivery, message.error = ClientMessage.Delivery.FAILED, str(getattr(error, 'message', error))[:300]
        if retry and whatsapp_retry.server_down(error):  # it never reached WhatsApp: try again in the background
            message.delivery, message.error = ClientMessage.Delivery.RETRYING, whatsapp_retry.WAITING
    message.save()
    if message.delivery == ClientMessage.Delivery.RETRYING:
        transaction.on_commit(lambda: whatsapp_retry.start(message.pk, retry))
    if message.delivery == ClientMessage.Delivery.FAILED:
        audit.record(request, 'message.send', 'Message not delivered', about(lead, channel), result='alert')
        if channel == 'email':
            from .mailboxes import MailboxProblem
            if isinstance(failure, MailboxProblem):
                raise ValidationError(str(failure))
            raise ValidationError('The email could not be delivered. It is saved on the timeline as not delivered.')
        raise ValidationError(f'The {"text" if channel == "sms" else "WhatsApp message"} could not be delivered: {message.error}')
    if template:
        MessageTemplate.objects.filter(pk=template.pk).update(uses=template.uses + 1)
    audit.record(request, 'message.send', 'Sent a message to a client' + ('' if to == 'main' else f' ({"the alternate contact" if to == "alt" else "main and alternate contacts"})'), about(lead, channel))
    return message


def record_inbound(lead, channel, body, subject='', at=None):
    """A message from the client (called by the WhatsApp and SMS connections when they exist)."""
    extra = {'at': at} if at else {}
    return ClientMessage.objects.create(lead=lead, channel=channel, direction='in', subject=subject, body=body,
                                        delivery=ClientMessage.Delivery.RECEIVED, seen=False, **extra)
