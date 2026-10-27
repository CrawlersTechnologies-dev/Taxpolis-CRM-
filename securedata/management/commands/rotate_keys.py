from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from securedata import crypto

# Every encrypted column: (table, column). Add new encrypted fields here when they are created.
ENCRYPTED_COLUMNS = [
    ('securedata_protecteddetails', 'ssn'),
    ('securedata_protecteddetails', 'bank_routing'),
    ('securedata_protecteddetails', 'bank_account'),
]


class Command(BaseCommand):
    help = ('Re-encrypt every protected value with the newest key. To change keys: put the new key FIRST in '
            'FIELD_ENCRYPTION_KEYS (comma-separated, old keys after it), run this, then remove the old key.')

    def handle(self, *args, **options):
        done = 0
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                for table, column in ENCRYPTED_COLUMNS:
                    # Only the stored ciphertext is read and written: no value is ever decrypted into view.
                    cursor.execute(f'SELECT id, {column} FROM {table} WHERE {column} IS NOT NULL')
                    for pk, stored in cursor.fetchall():
                        cursor.execute(f'UPDATE {table} SET {column} = %s WHERE id = %s', [crypto.rotate(stored), pk])
                        done += 1
        except crypto.DecryptionError as err:
            raise CommandError(f'Stopped. No changes were saved. {err}')
        self.stdout.write(self.style.SUCCESS(f'{done} protected values re-encrypted with the newest key.'))
