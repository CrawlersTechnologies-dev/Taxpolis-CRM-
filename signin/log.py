from .models import AuthEvent


def client_ip(request):
    """The caller's IP address. Behind a proxy later, this needs the proxy's
    forwarded-for header, trusted only from that proxy."""
    return request.META.get('REMOTE_ADDR') or None


def log_event(request, kind, email='', profile=None, detail=''):
    """Write one line to the sign-in log. Pass no codes, tokens or passwords."""
    return AuthEvent.objects.create(
        kind=kind, email=(email or '').strip().lower(), profile=profile, detail=detail[:300],
        ip=client_ip(request) if request else None,
        user_agent=(request.META.get('HTTP_USER_AGENT', '') if request else '')[:300],
    )
