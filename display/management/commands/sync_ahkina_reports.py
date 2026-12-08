from datetime import date, timedelta
from zoneinfo import ZoneInfo

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from display.services.ahkina import AhkinaError, sync_report


class Command(BaseCommand):
    help = 'Pull a completed Ehkina daily report into the CRM.'

    def add_arguments(self, parser):
        parser.add_argument('--date', type=date.fromisoformat, help='Report day in Beirut, YYYY-MM-DD')

    def handle(self, *args, **options):
        today = timezone.localdate(timezone=ZoneInfo('Asia/Beirut'))
        day = options['date'] or today - timedelta(days=1)
        if day >= today:
            raise CommandError('Select a completed Beirut calendar day.')
        try:
            report = sync_report(day)
        except AhkinaError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.SUCCESS(f'Saved {len(report.metrics)} metrics for {report.date}'))
