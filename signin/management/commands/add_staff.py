from django.core.management.base import BaseCommand, CommandError
from django.core.validators import validate_email
from django.core.exceptions import ValidationError

from accounts.models import Profile, Role

from ...log import log_event
from ...models import AuthEvent


class Command(BaseCommand):
    help = ('Add a staff member as "invited" from the terminal. Needed for the first Owner, '
            'since only an Owner can add staff in the app.')

    def add_arguments(self, parser):
        parser.add_argument('email')
        parser.add_argument('role', choices=[r.value for r in Role if r != Role.CLIENT])
        parser.add_argument('full_name')

    def handle(self, *args, email, role, full_name, **options):
        email = email.strip().lower()
        try:
            validate_email(email)
        except ValidationError:
            raise CommandError(f'"{email}" is not a valid email address.')
        existing = Profile.objects.filter(email=email).first()
        if existing:
            self.stdout.write(f'{email} is already on the list as {existing.get_role_display()} ({existing.status}). '
                              'Nothing changed.')
            return
        profile = Profile.objects.create(email=email, full_name=full_name.strip(), role=role,
                                         status=Profile.Status.INVITED)
        log_event(None, AuthEvent.Kind.STAFF_ADDED, email=email, profile=profile,
                  detail=f'{profile.get_role_display()} · added from the terminal')
        self.stdout.write(self.style.SUCCESS(f'Added {full_name} <{email}> as {profile.get_role_display()} (invited).'))
