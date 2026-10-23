from django.apps import AppConfig
from django.db.models.signals import post_migrate


class AccountsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'accounts'

    def ready(self):
        from .dblock import lock_after_migrate

        # Lock every new table from Supabase's Data API after each migrate.
        post_migrate.connect(lock_after_migrate, dispatch_uid='accounts.lock_after_migrate')
