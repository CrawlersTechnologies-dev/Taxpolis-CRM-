"""Consent to text messages: the exact wording, and one place that records every change.

`record()` switches the client's text setting (Lead.consent_sms) and adds a line of proof (TextConsent) in one go,
so the setting and the proof can never disagree. Nothing here sends a text."""
from audit import core as audit

from .models import TextConsent

VERSION = '2026-11'
# The wording the client sees beside the box. If it changes, change VERSION too, so old proof still shows what was agreed to.
WORDING = ('I agree to receive text messages from Taxpolis about my tax filing (status updates, document requests and reminders). '
           'Message frequency varies. Message and data rates may apply. Reply STOP to cancel, HELP for help. '
           'Agreeing is not a condition of buying our services.')


def _ip(request):
    if request is None:
        return None
    return (request.META.get('REMOTE_ADDR') or None)


def record(lead, given, source, request=None, with_wording=True):
    """Set the client's text setting and keep the proof. Does nothing (returns None) if the setting is already that way."""
    if bool(lead.consent_sms) == bool(given) and TextConsent.objects.filter(lead=lead).exists():
        return None
    lead.consent_sms = bool(given)
    lead.save(update_fields=['consent_sms'])
    line = TextConsent.objects.create(lead=lead, given=bool(given), source=source, ip=_ip(request),
                                      wording_version=VERSION if with_wording else '', wording=WORDING if with_wording else '')
    if source in (TextConsent.Source.PORTAL, TextConsent.Source.STAFF):
        audit.record(request, 'sms.consent' if given else 'sms.consent_withdrawn',
                     'The client agreed to text messages' if given else 'The client turned text messages off',
                     f'{lead.lead_id} · {lead.name}', result='ok' if given else 'alert')
    return line


def latest(lead):
    """The newest line of proof for this client, or None."""
    return TextConsent.objects.filter(lead=lead).first()


def summary(lead):
    """What the screens show: is it on, since when, and how."""
    line = latest(lead)
    return {'on': bool(lead.consent_sms), 'since': line.at if line else None, 'how': line.get_source_display() if line else '',
            'proof': bool(line and line.given and line.wording)}
