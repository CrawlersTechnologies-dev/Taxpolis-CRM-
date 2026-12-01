from django.db import models

from accounts.models import Profile, Role


class Task(models.Model):
    """A to-do on someone's My work page, e.g. "First call: Imran Das".

    Given to one person, or to everyone in a role when nobody is named.
    """

    title = models.CharField(max_length=200)
    assignee = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.CASCADE, related_name='tasks')
    role = models.CharField(max_length=20, choices=Role.choices, blank=True)
    due_at = models.DateTimeField(null=True, blank=True)
    done = models.BooleanField(default=False, db_index=True)
    done_at = models.DateTimeField(null=True, blank=True)
    # What the task is about. Leads for now; cases and tickets join in later phases.
    lead = models.ForeignKey('leads.Lead', null=True, blank=True, on_delete=models.CASCADE, related_name='tasks')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['done', 'due_at']

    def __str__(self):
        return self.title


class Notification(models.Model):
    """One item in someone's notification bell."""

    recipient = models.ForeignKey(Profile, on_delete=models.CASCADE, related_name='notifications')
    text = models.CharField(max_length=300)
    lead = models.ForeignKey('leads.Lead', null=True, blank=True, on_delete=models.CASCADE, related_name='+')
    # Where it opens when it isn't about a lead, as an app address like "chat/12" (a team chat).
    target = models.CharField(max_length=60, blank=True, db_index=True)
    read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        # Newest first; the id breaks ties for items created at the same moment.
        ordering = ['-created_at', '-id']

    def __str__(self):
        return self.text
