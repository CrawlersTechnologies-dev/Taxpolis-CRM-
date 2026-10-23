from django.contrib import admin

from .models import Lead, LeadEvent, LeadSource


@admin.register(LeadSource)
class LeadSourceAdmin(admin.ModelAdmin):
    list_display = ['name', 'prefix', 'next_number', 'order']


class LeadEventInline(admin.TabularInline):
    model = LeadEvent
    extra = 0
    readonly_fields = ['at', 'kind', 'text', 'by']
    can_delete = False


@admin.register(Lead)
class LeadAdmin(admin.ModelAdmin):
    list_display = ['lead_id', 'name', 'phone', 'visa', 'state', 'status', 'owner', 'source', 'last_touch_at']
    list_filter = ['status', 'source', 'visa']
    search_fields = ['lead_id', 'name', 'email', 'phone']
    readonly_fields = ['lead_id', 'phone_key', 'email_key', 'created_at', 'last_touch_at']
    inlines = [LeadEventInline]
