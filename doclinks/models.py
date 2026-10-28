import uuid

from django.db import models
from django.utils import timezone

from accounts.models import Profile


class DocLink(models.Model):
    """The secret link a client uses to upload their documents. Only a keyed hash of the secret is kept.

    One case has at most one live link: making a new one retires the old."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    case = models.ForeignKey('cases.Case', on_delete=models.CASCADE, related_name='doc_links')
    secret_hash = models.CharField(max_length=64)
    created_by = models.ForeignKey(Profile, null=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)
    first_opened_at = models.DateTimeField(null=True, blank=True)
    last_opened_at = models.DateTimeField(null=True, blank=True)
    opens = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['-created_at']

    @property
    def live(self):
        return self.revoked_at is None and self.expires_at > timezone.now()


class StoredFile(models.Model):
    """One uploaded version of one document. The bytes are on disk, encrypted; every version is kept."""

    document = models.ForeignKey('cases.CaseDocument', on_delete=models.CASCADE, related_name='stored_files')
    version = models.PositiveSmallIntegerField()
    blob = models.CharField(max_length=40, unique=True)  # the random file name on disk
    original_name = models.CharField(max_length=200)
    content_type = models.CharField(max_length=60)
    size = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)  # of the plain file, to prove it was not changed
    source = models.CharField(max_length=10, default='link')  # 'link' (the client) or 'staff'
    uploaded_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    uploaded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-version']
        constraints = [models.UniqueConstraint(fields=['document', 'version'], name='one_file_per_version')]
