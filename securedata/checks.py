from cryptography.fernet import Fernet
from django.conf import settings
from django.core.checks import Error, register


@register()
def encryption_key_check(app_configs=None, **kwargs):
    """Refuse to run without a valid key: protected details must never be stored unencrypted."""
    keys = settings.FIELD_ENCRYPTION_KEYS
    if not keys:
        return [Error(
            'FIELD_ENCRYPTION_KEYS is not set.',
            hint='Make a key with the command in backend/.env.example and add it to backend/.env. Back it up safely: '
                 'without it the protected details can never be read again.',
            id='securedata.E001',
        )]
    for key in keys:
        try:
            Fernet(key.encode())
        except Exception:
            return [Error('A key in FIELD_ENCRYPTION_KEYS is not a valid key.', hint='Each key is 44 characters, made with the command in backend/.env.example.', id='securedata.E002')]
    return []
