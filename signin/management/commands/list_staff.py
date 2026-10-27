from django.core.management.base import BaseCommand

from accounts.models import Profile


class Command(BaseCommand):
    help = 'List everyone on the team list: email, role, status and whether Google is linked.'

    def handle(self, *args, **options):
        for p in Profile.objects.order_by('id'):
            google = 'google linked' if p.google_sub else 'not signed in yet'
            self.stdout.write(f'{p.id:>3}  {p.email:<42} {p.get_role_display():<18} {p.status:<12} {google}')
