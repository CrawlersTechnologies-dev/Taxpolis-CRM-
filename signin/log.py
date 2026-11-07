from audit import core as audit

from .models import AuthEvent

client_ip = audit.client_ip

# The sign-in events that also go into the audit log: code, what it says, and its result.
AUDITED = {
    AuthEvent.Kind.SIGNED_IN: ('login.ok', 'Signed in', 'ok'),
    AuthEvent.Kind.CLIENT_SIGNED_IN: ('client.login', 'Client signed in to the portal', 'ok'),
    AuthEvent.Kind.CLIENT_LOCKED: ('client.locked', 'Client portal sign-in locked after wrong codes', 'blocked'),
    AuthEvent.Kind.GOOGLE_REJECTED: ('login.blocked', 'Sign-in refused (Google account not on the team list)', 'blocked'),
    AuthEvent.Kind.OTP_LOCKED: ('login.locked', 'Too many wrong codes · sign-in locked', 'blocked'),
    AuthEvent.Kind.RATE_LIMITED: ('login.limited', 'Too many code requests · blocked', 'blocked'),
    AuthEvent.Kind.STAFF_ADDED: ('staff.add', 'Staff added', 'ok'),
    AuthEvent.Kind.TOTP_ENROLLED: ('login.totp.on', 'Set up an authenticator app', 'ok'),
    AuthEvent.Kind.TOTP_LOCKED: ('login.totp.locked', 'Too many wrong authenticator codes · sign-in locked', 'blocked'),
    AuthEvent.Kind.RECOVERY_USED: ('login.recovery', 'Signed in with a recovery code', 'alert'),
}


def log_event(request, kind, email='', profile=None, detail=''):
    """Write one line to the sign-in log (and, for the important ones, the audit log).
    Pass no codes, tokens or passwords."""
    event = AuthEvent.objects.create(
        kind=kind, email=(email or '').strip().lower(), profile=profile, detail=detail[:300],
        ip=client_ip(request) if request else None,
        user_agent=(request.META.get('HTTP_USER_AGENT', '') if request else '')[:300],
    )
    if kind in AUDITED:
        action, text, result = AUDITED[kind]
        if kind == AuthEvent.Kind.STAFF_ADDED:
            # The person who added them is the actor; the new person goes in the record.
            audit.record(request, action, text, f'{event.email} · {detail}' if detail else event.email, result)
        else:
            who = profile.full_name if profile else event.email
            audit.record(request, action, text, event.email if profile else '', result, user=profile, label=who)
    if kind == AuthEvent.Kind.SIGNED_IN or kind in (AuthEvent.Kind.GOOGLE_REJECTED, AuthEvent.Kind.OTP_WRONG, AuthEvent.Kind.OTP_EXPIRED, AuthEvent.Kind.OTP_LOCKED, AuthEvent.Kind.TOTP_WRONG, AuthEvent.Kind.TOTP_LOCKED):
        from compliance import loginalerts  # alerts must never get in the way of signing in
        loginalerts.check(event)
    return event
