"""Which business WhatsApp number a message goes out from, and who sees the replies written to each number.

The Owner sets this on Admin → WhatsApp numbers: each number lists the teams that send from it. Teams named on no number use the
default number. With no numbers saved nothing changes (Invytra's own default, everyone sees everything).
"""
from accounts.models import Role

from . import invytra
from .models import ClientMessage, WhatsAppNumber

SEE_ALL = (Role.OWNER, Role.COMPLIANCE)  # the Owner and Compliance can read every number's chats


def rows():
    return list(WhatsAppNumber.objects.all())


def effective_teams(number, every=None):
    """Teams that use this number: the ones named on it, plus (for the default number) every team named on no number."""
    every = every if every is not None else rows()
    named = {t for n in every for t in n.teams}
    teams = set(number.teams)
    if number.is_default:
        teams |= {r.value for r in Role if r not in (Role.OWNER, Role.CLIENT)} - named
    return teams


def sending_for(profile):
    """Digits of the number this person's team sends from, or '' to let Invytra choose (nothing set up)."""
    every = rows()
    for n in every:
        if profile.role in effective_teams(n, every):
            return n.phone
    default = next((n for n in every if n.is_default), None)
    return default.phone if default else ''


def reply_number(lead, profile):
    """A free-text reply goes out from the number the client last wrote to (the 24-hour window belongs to that number);
    otherwise from the sender's team number."""
    last = ClientMessage.objects.filter(lead=lead, channel='whatsapp', direction='in').exclude(number='').order_by('-at', '-id').first()
    if last and WhatsAppNumber.objects.filter(phone=last.number).exists():
        return last.number
    return sending_for(profile)


def may_see(profile, number):
    """May this person read WhatsApp messages on this business number? Blank or unknown numbers (older messages) are open to all."""
    every = rows()
    if profile.role in SEE_ALL or not number or len(every) < 2:
        return True
    match = next((n for n in every if n.phone == number), None)
    return True if match is None else profile.role in effective_teams(match, every)


def hidden_numbers(profile):
    """Business numbers this person must not read (for filtering lists)."""
    every = rows()
    if profile.role in SEE_ALL or len(every) < 2:
        return []
    return [n.phone for n in every if profile.role not in effective_teams(n, every)]
