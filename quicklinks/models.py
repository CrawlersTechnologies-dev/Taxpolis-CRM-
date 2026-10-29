from django.db import models


class QuickLink(models.Model):
    """A link to an official tax tool or form, shown to clients on their Tax tools page. Managed by the Owner."""

    group = models.CharField(max_length=60)
    label = models.CharField(max_length=120)
    url = models.URLField(max_length=300)
    icon = models.CharField(max_length=20, default='link')
    on = models.BooleanField(default=True)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['order', 'id']

    def __str__(self):
        return f'{self.group} · {self.label}'
