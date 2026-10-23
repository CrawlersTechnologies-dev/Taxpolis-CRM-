from django.contrib import admin

from .models import Notification, Task


@admin.register(Task)
class TaskAdmin(admin.ModelAdmin):
    list_display = ['title', 'assignee', 'role', 'due_at', 'done']
    list_filter = ['done', 'role']


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ['text', 'recipient', 'created_at', 'read_at']
