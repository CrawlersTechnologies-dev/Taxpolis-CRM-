from django.contrib import admin

from .models import AuditEntry


@admin.register(AuditEntry)
class AuditEntryAdmin(admin.ModelAdmin):
    """Read-only: the log can be looked at here but never added to, edited or deleted."""

    list_display = ['at', 'user_label', 'event', 'record', 'result']
    list_filter = ['result']
    search_fields = ['user_label', 'event', 'record']

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
