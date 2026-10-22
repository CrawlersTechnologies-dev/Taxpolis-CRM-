from django.contrib import admin

from .models import Profile


@admin.register(Profile)
class ProfileAdmin(admin.ModelAdmin):
    list_display = ['full_name', 'email', 'role', 'is_active', 'updated_at']
    list_filter = ['role', 'is_active']
    search_fields = ['full_name', 'email', 'supabase_user_id']
    readonly_fields = ['created_at', 'updated_at']
