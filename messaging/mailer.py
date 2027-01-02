"""Which address an email to a client goes out from (client's rule, 2 Jan 2027):

- Sign-in and confirmation codes (OTPs) go from the system address (DEFAULT_FROM_EMAIL, e.g. no-reply@taxpolis.com).
- Anything a staff member sends a client (messages, replies, estimates, document links, invoices, reminders, referral rewards)
  goes from that person's own mailbox (My email), so the client's reply reaches them. `staff_mail` refuses when the person has
  no working mailbox instead of quietly using the system address.
- Automatic notices (return filed, CPA call booked, portal invite) go from the sender's mailbox when they have one; otherwise
  from the system address with Reply-To set to EMAIL_REPLY_TO (e.g. support@taxpolis.com), so a reply never lands in no-reply.
"""
from django.conf import settings
from django.core.mail import EmailMultiAlternatives

from . import mailboxes

NO_MAILBOX = ('Your email isn’t set up yet, so this can’t go from your address. Ask the Admin to add it in Team accounts → Email, '
              'then add your app password in My email (account menu).')


def reply_to():
    return [settings.EMAIL_REPLY_TO] if getattr(settings, 'EMAIL_REPLY_TO', '') else []


def _send(mail, sender, own):
    try:
        mail.send(fail_silently=False)
    except Exception as error:
        if own:  # the person's own account refused: say why, so they can fix it in My email
            raise mailboxes.MailboxProblem('Your connected email could not send this: ' + mailboxes.mark_failed(sender, error) + ' Fix it in My email (account menu).')
        raise


def staff_mail(sender, subject, body, to, html=None, attachments=None):
    """From the staff member's own mailbox only. Raises MailboxProblem (a plain reason) when they have none or it fails."""
    own = mailboxes.sender_for(sender) if sender else None
    if not own:
        raise mailboxes.MailboxProblem(NO_MAILBOX)
    connection, from_email = own
    mail = EmailMultiAlternatives(subject=subject, body=body, from_email=from_email, to=[a for a in to if a], connection=connection)
    if html:
        mail.attach_alternative(html, 'text/html')
    for name, data, mime in attachments or ():  # files the server read itself, never from the browser
        mail.attach(name, data, mime)
    _send(mail, sender, own)


def notice_mail(subject, body, to, sender=None):
    """An automatic notice: the sender's mailbox if they have a working one, else the system address with Reply-To."""
    own = None
    if sender is not None and getattr(sender, 'is_staff_member', True):
        try:
            own = mailboxes.sender_for(sender)
        except mailboxes.MailboxProblem:
            own = None
    if own:
        connection, from_email = own
        mail = EmailMultiAlternatives(subject=subject, body=body, from_email=from_email, to=[a for a in to if a], connection=connection)
    else:
        mail = EmailMultiAlternatives(subject=subject, body=body, from_email=settings.DEFAULT_FROM_EMAIL, to=[a for a in to if a], reply_to=reply_to())
    _send(mail, sender, own)
