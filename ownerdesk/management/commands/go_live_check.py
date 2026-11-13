from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from accounts.models import Profile, Role
from audit import core as audit
from config.prodcheck import problems


class Command(BaseCommand):
    help = 'Checks that this server is ready for real clients: safe settings, migrations applied, an Owner exists, no sample data, audit log intact.'

    def handle(self, *args, **options):
        bad, good = [], []

        def check(ok, yes, no):
            (good if ok else bad).append(yes if ok else no)

        found = problems({
            'DEBUG': settings.DEBUG, 'SECRET_KEY': settings.SECRET_KEY, 'AUTH_TOKEN_SIGNING_KEY': settings.AUTH_TOKEN_SIGNING_KEY,
            'FIELD_ENCRYPTION_KEYS': settings.FIELD_ENCRYPTION_KEYS, 'DEV_VIEW_AS': settings.DEV_VIEW_AS, 'ALLOWED_HOSTS': settings.ALLOWED_HOSTS,
            'CORS_ALLOWED_ORIGINS': settings.CORS_ALLOWED_ORIGINS, 'PORTAL_URL': settings.PORTAL_URL, 'EMAIL_BACKEND': settings.EMAIL_BACKEND,
            'EMAIL_HOST_USER': settings.EMAIL_HOST_USER, 'GOOGLE_CLIENT_ID': settings.GOOGLE_CLIENT_ID,
            'DB_ENGINE': settings.DATABASES['default']['ENGINE'], 'SECURE_SSL_REDIRECT': getattr(settings, 'SECURE_SSL_REDIRECT', False),
            'TWILIO_MODE': settings.TWILIO_MODE, 'TWILIO_KEYS': [settings.TWILIO_ACCOUNT_SID, settings.TWILIO_API_KEY_SID, settings.TWILIO_API_KEY_SECRET, settings.TWILIO_PHONE_NUMBER],
        })
        check(not found, 'Settings are safe for production.', 'Settings: ' + ' | '.join(found))
        check(getattr(settings, 'PRODUCTION', False), 'DJANGO_ENV=production is on.', 'DJANGO_ENV is not "production" in backend/.env.')

        ex = MigrationExecutor(connection)
        pending = ex.migration_plan(ex.loader.graph.leaf_nodes())
        check(not pending, 'All database migrations are applied.', f'{len(pending)} migration(s) not applied: run manage.py migrate.')

        owners = Profile.objects.filter(role=Role.OWNER, status='active').count()
        check(owners >= 1, f'{owners} active Owner account(s).', 'There is no active Owner. Run manage.py add_staff.')

        from seeding.core import has_demo_data
        check(not has_demo_data(), 'No sample data in the database.', 'Sample data is still in the database. Run manage.py seed_demo --wipe.')

        ok, checked, first = audit.verify()
        check(ok, f'Audit log is intact ({checked} entries).', f'Audit log does not match its fingerprints at entry {first}.')

        try:
            from securedata.fields import EncryptedTextField  # noqa: F401
            from cryptography.fernet import Fernet
            Fernet(settings.FIELD_ENCRYPTION_KEYS[0]).encrypt(b'x')
            good.append('Encryption key works.')
        except Exception:
            bad.append('Encryption key is missing or invalid.')

        for g in good:
            self.stdout.write(self.style.SUCCESS('  OK   ' + g))
        for b in bad:
            self.stdout.write(self.style.ERROR('  FIX  ' + b))
        self.stdout.write('')
        self.stdout.write('Also do by hand (the computer cannot check these): FIELD_ENCRYPTION_KEYS is backed up outside the server; a backup restored successfully once; '
                          'the Stripe and WhatsApp/SMS providers are on live keys; the Google sign-in client lists the real site address.')
        if bad:
            raise CommandError(f'{len(bad)} thing(s) to fix before going live.')
        self.stdout.write(self.style.SUCCESS('Ready to go live.'))
