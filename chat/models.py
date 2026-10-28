from django.db import models
from django.utils import timezone

from accounts.models import Profile


class Channel(models.Model):
    """A chat between staff: a direct message between two people, or a named group."""

    class Kind(models.TextChoices):
        DM = 'dm', 'Direct message'
        GROUP = 'group', 'Group'

    kind = models.CharField(max_length=5, choices=Kind.choices)
    name = models.CharField(max_length=60, blank=True)
    # "3-7" for the DM between profiles 3 and 7, so the same two people never get two chats.
    dm_key = models.CharField(max_length=40, unique=True, null=True, blank=True)
    created_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(default=timezone.now)


class Member(models.Model):
    """Someone in a channel, and the moment they last read it (everything after it is unread)."""

    channel = models.ForeignKey(Channel, on_delete=models.CASCADE, related_name='members')
    profile = models.ForeignKey(Profile, on_delete=models.CASCADE, related_name='chat_memberships')
    last_read_at = models.DateTimeField(default=timezone.now)
    joined_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['channel', 'profile'], name='one_membership_per_person')]


class Message(models.Model):
    """One line in a channel. `by` is empty for system lines ("Anita added Priya"). Messages are never edited or deleted."""

    channel = models.ForeignKey(Channel, on_delete=models.CASCADE, related_name='messages')
    by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    text = models.TextField()
    at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ['at', 'id']
        indexes = [models.Index(fields=['channel', 'at'])]
