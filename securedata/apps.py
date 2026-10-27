from django.apps import AppConfig


class SecuredataConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'securedata'

    def ready(self):
        from . import checks  # noqa: F401  (registers the key check)
