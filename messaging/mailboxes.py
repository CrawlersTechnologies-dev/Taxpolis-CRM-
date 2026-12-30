"""Each staff member can connect their own email account (account menu → My email), so the emails they send to clients from the CRM
go out from their own address. Without one, emails go from the company account (EMAIL_HOST_USER in backend/.env), as before.

How it connects: plain SMTP with an app password (Gmail, Google Workspace, Outlook / Microsoft 365, Zoho or any mail server). The sign-in
is checked before anything is saved. The password is stored encrypted with FIELD_ENCRYPTION_KEYS and never sent back to the browser.
"""
import smtplib
import socket
from email.utils import formataddr

from django.core.mail import get_connection
from django.core.validators import validate_email
from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils import timezone
from rest_framework import status as http
from rest_framework.response import Response
from rest_framework.views import APIView

from audit import core as audit
from securedata import crypto

from .models import AgentMailbox

TIMEOUT = 15

# Ready-made settings, so an agent only types their address and app password.
PROVIDERS = {
    'gmail': {'label': 'Gmail / Google Workspace', 'host': 'smtp.gmail.com', 'port': 587, 'security': 'tls',
              'help': 'Turn on 2-Step Verification in your Google account, then create an app password (myaccount.google.com → Security → App passwords) and paste it here. Your normal Gmail password will not work.'},
    'outlook': {'label': 'Outlook / Microsoft 365', 'host': 'smtp.office365.com', 'port': 587, 'security': 'tls',
                'help': 'Use your email and password, or an app password if your account has two-step sign-in. Your admin may need to allow "Authenticated SMTP" for your mailbox.'},
    'zoho': {'label': 'Zoho Mail', 'host': 'smtp.zoho.in', 'port': 587, 'security': 'tls',
             'help': 'Create an app-specific password in Zoho (Security → App passwords). Use smtp.zoho.com instead if your account is not on Zoho India.'},
    'other': {'label': 'Other mail server', 'host': '', 'port': 587, 'security': 'tls', 'help': 'Ask your email provider for the SMTP server, port and security.'},
}


class MailboxProblem(Exception):
    pass


def _connection(host, port, security, username, password):
    return get_connection('django.core.mail.backends.smtp.EmailBackend', host=host, port=port, username=username, password=password,
                          use_tls=security == 'tls', use_ssl=security == 'ssl', timeout=TIMEOUT, fail_silently=False)


def _plain_reason(error):
    """What went wrong, in words an agent can act on (never the password)."""
    if isinstance(error, smtplib.SMTPAuthenticationError):
        return 'The email account did not accept the sign-in. Check the address and use an app password, not your normal password.'
    if isinstance(error, (socket.gaierror, ConnectionRefusedError)):
        return 'Could not find that mail server. Check the server name and port.'
    if isinstance(error, (socket.timeout, TimeoutError)):
        return 'The mail server did not answer in time. Check the server, port and security setting.'
    if isinstance(error, smtplib.SMTPException):
        return f'The mail server refused: {str(error)[:150]}'
    return f'Could not connect to the mail server ({type(error).__name__}).'


def check_sign_in(host, port, security, username, password):
    """Open and close a connection to prove the settings work. Raises MailboxProblem with a plain reason."""
    conn = _connection(host, port, security, username, password)
    try:
        conn.open()
    except Exception as error:  # noqa: BLE001 - every failure is reported in plain words
        raise MailboxProblem(_plain_reason(error))
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


def sender_for(profile):
    """(connection, from address) for this person's own verified mailbox, or None to use the company account."""
    box = AgentMailbox.objects.filter(profile=profile, verified_at__isnull=False).first() if profile else None
    if not box:
        return None
    try:
        password = crypto.decrypt(box.password)
    except crypto.DecryptionError:
        raise MailboxProblem('Your connected email could not be used (its saved password cannot be read). Connect it again in My email.')
    return _connection(box.host, box.port, box.security, box.username, password), formataddr((box.name or profile.full_name, box.email))


def mark_failed(profile, error):
    """A send through the agent's mailbox failed: keep the reason so My email can show it."""
    AgentMailbox.objects.filter(profile=profile).update(last_error=_plain_reason(error)[:300])
    return _plain_reason(error)


def _public(box):
    if not box:
        return None
    return {'email': box.email, 'name': box.name, 'host': box.host, 'port': box.port, 'security': box.security, 'username': box.username,
            'has_password': bool(box.password),
            'connected': bool(box.verified_at), 'verified_at': box.verified_at, 'last_error': box.last_error}


def _owner_only(request):
    """Only the Owner (Admin) connects or changes a staff member's email: the client's decision (29 Dec 2026), so nobody can
    swap the address clients see from their own desk."""
    from accounts.models import Role
    if request.user.role != Role.OWNER:
        from rest_framework.exceptions import PermissionDenied
        raise PermissionDenied('Your email is set up by the Owner (Admin). Ask them to change it.')


class MyEmailView(APIView):
    """GET: the connected email (never the password). PUT: connect or change it (the sign-in is checked first). DELETE: disconnect.
    /me/email works on the signed-in person; /admin/staff/<id>/email on that staff member. Changes are for the Owner only."""

    def target(self, request, pk=None):
        if pk is None:
            return request.user
        from accounts.models import Profile, Role
        from django.shortcuts import get_object_or_404
        return get_object_or_404(Profile.objects.exclude(role=Role.CLIENT), pk=pk)

    def get(self, request, pk=None):
        if pk is not None:
            _owner_only(request)
        who = self.target(request, pk)
        box = AgentMailbox.objects.filter(profile=who).first()
        return Response({'mailbox': _public(box), 'providers': [{'key': k, **v} for k, v in PROVIDERS.items()],
                         'can_change': request.user.role == 'owner', 'for': who.full_name})

    def put(self, request, pk=None):
        """The Owner sets the address (and server, and the name clients see); the password is optional for them.
        The staff member themselves can only add or renew the app password for the address the Owner set (the client's rule, 30 Dec 2026)."""
        from accounts.models import Role
        who = self.target(request, pk)
        owner = request.user.role == Role.OWNER
        if pk is not None and not owner:
            _owner_only(request)
        d = request.data
        box = AgentMailbox.objects.filter(profile=who).first()
        if owner:
            email = str(d.get('email') or '').strip().lower()
            try:
                validate_email(email)
            except DjangoValidationError:
                return Response({'detail': 'Enter a valid email address.'}, status=http.HTTP_400_BAD_REQUEST)
            preset = PROVIDERS.get(str(d.get('provider') or 'other'), PROVIDERS['other'])
            host = str(d.get('host') or preset['host']).strip()
            security = str(d.get('security') or preset['security'])
            if security not in ('tls', 'ssl'):
                return Response({'detail': 'Choose STARTTLS or SSL.'}, status=http.HTTP_400_BAD_REQUEST)
            try:
                port = int(d.get('port') or preset['port'])
            except (TypeError, ValueError):
                return Response({'detail': 'The port must be a number, for example 587.'}, status=http.HTTP_400_BAD_REQUEST)
            if not host or not 0 < port < 65536:
                return Response({'detail': 'Enter the mail server and port.'}, status=http.HTTP_400_BAD_REQUEST)
            username = str(d.get('username') or email).strip()
            name = str(d.get('name') or '').strip()[:120]
        else:
            if not box:
                return Response({'detail': 'Your email address hasn’t been set up yet. Ask the Owner (Admin) to add it in Team accounts.'}, status=http.HTTP_400_BAD_REQUEST)
            email, host, port, security, username, name = box.email, box.host, box.port, box.security, box.username, box.name  # locked by the Owner
        gmail = host == PROVIDERS['gmail']['host']
        password = str(d.get('password') or '')
        password = password.replace(' ', '') if gmail else password
        if not password:
            if not owner:
                return Response({'detail': 'Enter your app password.'}, status=http.HTTP_400_BAD_REQUEST)
            if box and box.password and box.email == email:
                try:
                    password = crypto.decrypt(box.password)  # changing only the name or server keeps the saved password
                except crypto.DecryptionError:
                    password = ''
        if password:
            try:
                check_sign_in(host, port, security, username, password)
            except MailboxProblem as problem:
                audit.record(request, 'mailbox.connect', f'Tried to connect the email of {who.full_name} (sign-in refused)', email, result='alert')
                return Response({'detail': str(problem)}, status=http.HTTP_400_BAD_REQUEST)
        box = box or AgentMailbox(profile=who)
        box.email, box.name, box.host, box.port, box.security, box.username = email, name, host, port, security, username
        if password:
            box.password, box.verified_at, box.last_error = crypto.encrypt(password), timezone.now(), ''
        else:  # the Owner set the address only: it waits for the person's own app password
            box.password, box.verified_at, box.last_error = '', None, ''
        box.save()
        what = ('Connected' if password else 'Set the address of') + f' the email of {who.full_name}' if who != request.user or owner else 'Added their app password'
        audit.record(request, 'mailbox.connect', what, email)
        return self.get(request, pk)

    def delete(self, request, pk=None):
        _owner_only(request)
        who = self.target(request, pk)
        box = AgentMailbox.objects.filter(profile=who).first()
        if box:
            audit.record(request, 'mailbox.disconnect', f'Disconnected the email of {who.full_name}', box.email)
            box.delete()
        return self.get(request, pk)


class MyEmailTestView(APIView):
    """Send a test email from the connected account to itself, to see it really arrives (the Owner, for anyone's email)."""

    def post(self, request, pk=None):
        if pk is not None:
            _owner_only(request)
        who = MyEmailView().target(request, pk)
        from django.core.mail import EmailMessage
        try:
            found = sender_for(who)
        except MailboxProblem as problem:
            return Response({'detail': str(problem)}, status=http.HTTP_400_BAD_REQUEST)
        if not found:
            return Response({'detail': 'Connect your email first.'}, status=http.HTTP_400_BAD_REQUEST)
        conn, from_email = found
        box = who.mailbox
        try:
            EmailMessage(subject='Taxpolis CRM · test email', body='This test was sent from the Taxpolis CRM through your connected email. Emails you send to clients from the CRM will come from this address.',
                         from_email=from_email, to=[box.email], connection=conn).send(fail_silently=False)
        except Exception as error:  # noqa: BLE001
            return Response({'detail': mark_failed(who, error)}, status=http.HTTP_400_BAD_REQUEST)
        AgentMailbox.objects.filter(pk=box.pk).update(last_error='', verified_at=timezone.now())
        audit.record(request, 'mailbox.test', f'Sent a test email from the email of {who.full_name}', box.email)
        return Response({'detail': f'Test email sent to {box.email}. Check that inbox.'})
