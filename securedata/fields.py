from django.core.exceptions import FieldError
from django.db import models

from . import crypto


class EncryptedTextField(models.TextField):
    """Text stored encrypted in the database and read back as plain text in Python.

    The database only ever sees ciphertext, so a database dump, a backup or a
    curious database user gets nothing readable. Because of that, the field
    cannot be searched or sorted; use a separate `*_last4` column to look
    people up.
    """

    description = 'Text stored encrypted'

    def get_prep_value(self, value):
        value = super().get_prep_value(value)
        if value is None or value == '':
            return None
        return crypto.encrypt(str(value))

    def from_db_value(self, value, expression, connection):
        return None if value is None else crypto.decrypt(value)

    def get_lookup(self, lookup_name):
        # Comparing ciphertext is meaningless (every encryption differs), so only "is it empty?" is allowed.
        if lookup_name != 'isnull':
            raise FieldError('Encrypted fields cannot be searched. Search a last-4 column instead.')
        return super().get_lookup(lookup_name)
