from django.conf import settings
from django.core.mail import send_mail
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = 'Send a test email with the current email settings (prints in the terminal in development).'

    def add_arguments(self, parser):
        parser.add_argument('to', help='Address to send the test email to')

    def handle(self, *args, **options):
        send_mail('Taxpolis test email', 'If you can read this, email sending works.',
                  settings.DEFAULT_FROM_EMAIL, [options['to']])
        backend = settings.EMAIL_BACKEND.rsplit('.', 2)[-2]
        self.stdout.write(self.style.SUCCESS(f'Sent to {options["to"]} using the "{backend}" email backend.'))
