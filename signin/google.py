"""Check a Google ID token from the "Sign in with Google" button.

Following Google's guide (developers.google.com/identity/gsi/web/guides/
verify-google-id-token): the signature against Google's public keys, the
issuer, our client ID as the audience, and the expiry. No client secret is
used or needed.
"""
from functools import lru_cache

import jwt
from django.conf import settings

GOOGLE_CERTS = 'https://www.googleapis.com/oauth2/v3/certs'
GOOGLE_ISSUERS = ['accounts.google.com', 'https://accounts.google.com']


class GoogleTokenError(Exception):
    """The token can't be trusted; the message is safe to log, not to show."""


@lru_cache(maxsize=1)
def google_keys():
    # Google rotates its keys; they're cached for an hour and an unknown key id refetches.
    return jwt.PyJWKClient(GOOGLE_CERTS, cache_jwk_set=True, lifespan=3600)


def verify_google_token(token):
    """The token's claims if Google signed it for our app; else GoogleTokenError."""
    if not settings.GOOGLE_CLIENT_ID:
        raise GoogleTokenError('GOOGLE_CLIENT_ID is not set in backend/.env')
    try:
        key = google_keys().get_signing_key_from_jwt(token)
        claims = jwt.decode(token, key.key, algorithms=['RS256'], audience=settings.GOOGLE_CLIENT_ID,
                            issuer=GOOGLE_ISSUERS, leeway=30,
                            options={'require': ['exp', 'iat', 'iss', 'aud', 'sub', 'email']})
    except jwt.PyJWKClientConnectionError:
        raise GoogleTokenError('could not reach Google to fetch its keys')
    except jwt.PyJWTError as e:
        raise GoogleTokenError(f'{type(e).__name__}: {e}')
    if claims.get('email_verified') is not True:
        raise GoogleTokenError('Google has not verified this email address')
    return claims
