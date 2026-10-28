"""Django's own login tokens, issued after Google + the emailed code.

Signed with AUTH_TOKEN_SIGNING_KEY (HS256, a secret only the server has).
They never carry permissions the server trusts: the role is always read
from the Profile on each request. Deactivating a Profile stops its tokens
at once, because every request checks the Profile.
"""
import uuid
from datetime import timedelta

import jwt
from django.conf import settings
from django.utils import timezone

ISSUER = 'taxpolis'
AUDIENCE = 'taxpolis-api'


def issue_token(profile, aal='aal2', amr=None):
    now = timezone.now()
    expires = now + timedelta(hours=settings.AUTH_TOKEN_HOURS)
    claims = {
        'iss': ISSUER, 'aud': AUDIENCE, 'sub': str(profile.id), 'jti': str(uuid.uuid4()),
        'iat': int(now.timestamp()), 'exp': int(expires.timestamp()),
        # How they proved who they are: Google, then the emailed code. Counted
        # as the staff second step ("aal2"). Tests may ask for a lower level.
        'amr': amr or ['google', 'email_otp'], 'aal': aal,
        # For the screen only; the server reads the role from the Profile.
        'role': profile.role,
    }
    return jwt.encode(claims, settings.AUTH_TOKEN_SIGNING_KEY, algorithm='HS256'), expires


def is_our_token(token):
    """True when the token says it's ours; it is then checked only with our key."""
    try:
        return jwt.decode(token, options={'verify_signature': False}).get('iss') == ISSUER
    except jwt.PyJWTError:
        return False


def decode_our_token(token):
    return jwt.decode(token, settings.AUTH_TOKEN_SIGNING_KEY, algorithms=['HS256'], audience=AUDIENCE,
                      issuer=ISSUER, leeway=30, options={'require': ['exp', 'iat', 'sub', 'aud', 'iss', 'jti']})
