"""Bell notifications for hand-offs between teams (the prototype's notify()).

When a file moves on, the team that now has it, and the Owner, get a line in their bell. A task alone only shows in My work.
"""
from accounts.models import Profile

from .models import Notification


def tell(text, lead, roles=(), people=(), skip=None):
    """Notify everyone active in `roles`, plus the named `people`, once each. `skip` (usually the person who did it) is left out."""
    who = {p.pk: p for p in Profile.objects.filter(role__in=list(roles), status=Profile.Status.ACTIVE)} if roles else {}
    for p in people:
        if p and p.status == Profile.Status.ACTIVE:
            who[p.pk] = p
    if skip is not None:
        who.pop(getattr(skip, 'pk', None), None)
    Notification.objects.bulk_create([Notification(recipient=p, text=text[:300], lead=lead) for p in who.values()])
