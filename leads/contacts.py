"""Alternate mobile and email: another number or address a client gave us. Checked the same way as the main ones."""
import re

from .models import phone_key

EMAIL_RE = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')


class AltProblem(ValueError):
    """What is wrong with an alternate contact: the field it belongs to, and a message the person can act on."""

    def __init__(self, field, message):
        super().__init__(message)
        self.field = field
        self.message = message


def clean_alt(alt_phone, alt_email, main_phone, main_email):
    """The checked (alt_phone, alt_email). Empty means "none". Raises AltProblem."""
    alt_phone, alt_email = (alt_phone or '').strip(), (alt_email or '').strip()
    if alt_phone:
        key = phone_key(alt_phone)
        if len(key) < 10:
            raise AltProblem('alt_phone', 'Enter an alternate number with at least 10 digits.')
        if key == phone_key(main_phone):
            raise AltProblem('alt_phone', 'That is already the main number. Enter a different one.')
    if alt_email:
        if not EMAIL_RE.match(alt_email) or len(alt_email) > 254:
            raise AltProblem('alt_email', 'Enter a valid alternate email address.')
        if alt_email.lower() == (main_email or '').strip().lower():
            raise AltProblem('alt_email', 'That is already the main email. Enter a different one.')
    return alt_phone, alt_email
