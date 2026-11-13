"""Refuses to start a production server with unsafe settings.

Production is switched on by DJANGO_ENV=production in backend/.env. Every problem is listed at once, in plain words,
so nothing unsafe ever runs by accident. Development and the tests are not affected."""
from cryptography.fernet import Fernet

MIN_SIGNING_KEY = 32  # bytes; the standard asks for at least 32 for HS256
WEAK_SECRETS = ('change-me', 'changeme', 'secret', 'password')


def problems(s):
    """`s` is a dict of the settings to check. Returns a list of plain-English problems (empty = fine)."""
    out = []
    if s.get('DEBUG'):
        out.append('DJANGO_DEBUG must be false in production (debug pages show secrets).')
    key = s.get('SECRET_KEY') or ''
    if len(key) < 40 or any(w in key.lower() for w in WEAK_SECRETS):
        out.append('DJANGO_SECRET_KEY is too short or still an example value. Make a new long random one.')
    if len((s.get('AUTH_TOKEN_SIGNING_KEY') or '').encode()) < MIN_SIGNING_KEY:
        out.append(f'AUTH_TOKEN_SIGNING_KEY must be at least {MIN_SIGNING_KEY} characters (python -c "import secrets; print(secrets.token_urlsafe(48))").')
    keys = s.get('FIELD_ENCRYPTION_KEYS') or []
    if not keys:
        out.append('FIELD_ENCRYPTION_KEYS is empty: SSN, bank and salary values could not be protected. Back the key up outside the server.')
    for k in keys:
        try:
            Fernet(k)
        except Exception:
            out.append('FIELD_ENCRYPTION_KEYS holds a key that is not valid.')
            break
    if s.get('DEV_VIEW_AS'):
        out.append('DEV_VIEW_AS must be false in production (it lets the Owner act as anyone).')
    hosts = [h.strip() for h in s.get('ALLOWED_HOSTS') or [] if h.strip()]
    if not hosts or '*' in hosts or any(h in ('localhost', '127.0.0.1') for h in hosts):
        out.append('DJANGO_ALLOWED_HOSTS must list only the real site name(s), not * or localhost.')
    origins = s.get('CORS_ALLOWED_ORIGINS') or []
    if not origins or any(not o.startswith('https://') for o in origins):
        out.append('CORS_ALLOWED_ORIGINS must list only https:// addresses of the real site.')
    if not str(s.get('PORTAL_URL') or '').startswith('https://'):
        out.append('PORTAL_URL must be the real https:// address clients open.')
    if 'console' in str(s.get('EMAIL_BACKEND') or 'console') or not s.get('EMAIL_HOST_USER'):
        out.append('Email is not set up: sign-in codes and client codes could not be sent. Fill in the EMAIL_ settings.')
    if not s.get('GOOGLE_CLIENT_ID'):
        out.append('GOOGLE_CLIENT_ID is empty: staff could not sign in.')
    if 'sqlite' in str(s.get('DB_ENGINE') or ''):
        out.append('Use PostgreSQL in production, not SQLite.')
    if not s.get('SECURE_SSL_REDIRECT'):
        out.append('HTTPS must be forced (SECURE_SSL_REDIRECT).')
    twilio = (s.get('TWILIO_MODE') or 'off').lower()
    if twilio == 'fake':
        out.append('TWILIO_MODE=fake is a simulator and must not run in production. Use live (with the keys) or off.')
    elif twilio == 'live' and not all(s.get('TWILIO_KEYS') or []):
        out.append('TWILIO_MODE=live needs TWILIO_ACCOUNT_SID, TWILIO_API_KEY_SID, TWILIO_API_KEY_SECRET and TWILIO_PHONE_NUMBER.')
    elif twilio not in ('off', 'live'):
        out.append('TWILIO_MODE must be off, fake or live.')
    return out
