from django.conf import settings
from django.core.checks import Error, register


@register()
def signing_key_check(app_configs=None, **kwargs):
    """Refuse to run without a strong key for Django's own login tokens."""
    key = settings.AUTH_TOKEN_SIGNING_KEY
    if len(key) < 32:
        return [Error(
            'AUTH_TOKEN_SIGNING_KEY is missing or shorter than 32 characters.',
            hint='Add a random key to backend/.env (see backend/.env.example for the command).',
            id='signin.E001',
        )]
    return []
