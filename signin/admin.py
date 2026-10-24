from django.contrib import admin

from .models import AuthEvent


@admin.register(AuthEvent)
class AuthEventAdmin(admin.ModelAdmin):
    """Read-only: the sign-in log is evidence, so nobody edits it here."""

    list_display = ['at', 'kind', 'email', 'ip', 'detail']
    list_filter = ['kind']
    search_fields = ['email', 'ip']

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
