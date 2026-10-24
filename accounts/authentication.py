"""Let DRF trust Supabase login tokens, after checking them.

The browser sends `Authorization: Bearer <access token>`. We check the token's
signature with the project's public keys (JWKS), its expiry, issuer and
audience, then load the person's Profile. The role always comes from Profile,
never from the token or the browser.
"""
import logging
from functools import lru_cache

import jwt
from django.conf import settings
from django.core.exceptions import ValidationError
from rest_framework import authentication, exceptions

from signin.tokens import is_our_token

from .models import Profile

# Supabase signs user tokens with the project's asymmetric key (ES256 here).
# The shared-secret HS256 algorithm is never accepted.
ALGORITHMS = ['ES256', 'RS256']
AUDIENCE = 'authenticated'
# Clocks are never perfectly in sync: a fresh token can look issued a moment
# "in the future" to this server. Allow that small gap, in seconds.
CLOCK_LEEWAY = 30

logger = logging.getLogger(__name__)


def issuer():
    return settings.SUPABASE_URL.rstrip('/') + '/auth/v1'


@lru_cache(maxsize=1)
def jwks_client():
    # Keys are cached for 10 minutes. An unknown key id triggers one refetch,
    # so a key rotation in Supabase is picked up without a restart.
    return jwt.PyJWKClient(issuer() + '/.well-known/jwks.json', cache_jwk_set=True, lifespan=600)


def decode_token(token):
    """Return the token's claims, or raise AuthenticationFailed."""
    try:
        signing_key = jwks_client().get_signing_key_from_jwt(token)
        return jwt.decode(
            token,
            signing_key.key,
            algorithms=ALGORITHMS,
            audience=AUDIENCE,
            issuer=issuer(),
            leeway=CLOCK_LEEWAY,
            options={'require': ['exp', 'iat', 'sub', 'aud', 'iss']},
        )
    except jwt.ExpiredSignatureError:
        raise exceptions.AuthenticationFailed('Your session has expired. Sign in again.')
    except jwt.PyJWKClientConnectionError:
        logger.warning('Token refused: could not fetch Supabase public keys')
        raise exceptions.AuthenticationFailed('Could not reach the sign-in service. Try again.')
    except jwt.PyJWTError as e:
        # The reason only, never the token itself.
        logger.warning('Token refused: %s: %s', type(e).__name__, e)
        raise exceptions.AuthenticationFailed('Invalid sign-in token.')


class SupabaseJWTAuthentication(authentication.BaseAuthentication):
    keyword = 'Bearer'

    def authenticate(self, request):
        header = authentication.get_authorization_header(request).split()
        if not header or header[0].lower() != self.keyword.lower().encode():
            return None  # No token: DRF treats the request as signed out.
        if len(header) != 2:
            raise exceptions.AuthenticationFailed('Invalid Authorization header.')
        token = header[1].decode('latin-1')
        if is_our_token(token):
            return None  # Django's own token: signin.authentication checks it.

        claims = decode_token(token)

        try:
            profile = Profile.objects.get(supabase_user_id=claims['sub'])
        except (Profile.DoesNotExist, ValidationError):
            raise exceptions.PermissionDenied('No CRM account for this login. Contact your Admin.')
        if not profile.can_sign_in:
            raise exceptions.PermissionDenied('This account is deactivated. Contact your Admin.')

        # request.user is the Profile; request.auth is the checked token claims.
        return profile, claims

    def authenticate_header(self, request):
        # Makes DRF answer 401 (not 403) when no valid token is sent.
        return self.keyword
