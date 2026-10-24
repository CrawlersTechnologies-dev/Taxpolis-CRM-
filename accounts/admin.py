from django.contrib import admin

from .models import Profile


@admin.register(Profile)
class ProfileAdmin(admin.ModelAdmin):
    list_display = ['full_name', 'email', 'role', 'status', 'updated_at']
    list_filter = ['role', 'status']
    search_fields = ['full_name', 'email', 'supabase_user_id', 'google_sub']
    readonly_fields = ['google_sub', 'invited_by', 'created_at', 'updated_at']
