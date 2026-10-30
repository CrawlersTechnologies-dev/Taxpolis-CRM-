import logging

import jwt
from rest_framework import authentication, exceptions

from accounts import phones
from accounts.models import Profile

from .tokens import decode_our_token, is_our_token

logger = logging.getLogger(__name__)


class TaxpolisTokenAuthentication(authentication.BaseAuthentication):
    """Accept Django's own login token (Google + emailed code).

    Only tokens that name us as issuer are handled here, and they are checked
    only with our secret key.
    """

    keyword = 'Bearer'

    def authenticate(self, request):
        header = authentication.get_authorization_header(request).split()
        if len(header) != 2 or header[0].lower() != b'bearer':
            return None
        token = header[1].decode('latin-1')
        if not is_our_token(token):
            return None
        try:
            claims = decode_our_token(token)
        except jwt.ExpiredSignatureError:
            raise exceptions.AuthenticationFailed('Your session has expired. Sign in again.')
        except jwt.PyJWTError as e:
            logger.warning('Token refused: %s: %s', type(e).__name__, e)
            raise exceptions.AuthenticationFailed('Invalid sign-in token.')
        profile = Profile.objects.filter(pk=claims['sub']).first() if claims['sub'].isdigit() else None
        if not profile:
            raise exceptions.PermissionDenied('No CRM account for this login. Contact your Admin.')
        if not profile.can_sign_in:
            raise exceptions.PermissionDenied('This account is deactivated. Contact your Admin.')
        phones.set_viewer(profile)
        return profile, claims

    def authenticate_header(self, request):
        return self.keyword
