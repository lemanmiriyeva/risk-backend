from django.core.management.base import BaseCommand

from meals import services


class Command(BaseCommand):
    help = (
        'Son cavab vaxtına 3 saatdan az qalmış menyular üçün hələ cavab verməyən əməkdaşlara xatırlatma göndərir. '
        'Cron / celery beat ilə saatda bir dəfə işlədin.'
    )

    def handle(self, *args, **options):
        sent = services.send_reminders()
        self.stdout.write(self.style.SUCCESS(f'{sent} xatırlatma göndərildi.'))
