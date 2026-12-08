from time import sleep

from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections

from display.services.ahkina import configured, retry_pending_summaries


class Command(BaseCommand):
    help = 'Retry due Ehkina conversation summaries.'

    def add_arguments(self, parser):
        parser.add_argument('--watch', action='store_true', help='Keep checking for due summaries.')

    def handle(self, *args, **options):
        if not configured('SUMMARY'):
            raise CommandError('Configure the Ehkina summary URL and API token first.')
        while True:
            close_old_connections()
            processed = retry_pending_summaries(limit=10)
            if processed or not options['watch']:
                self.stdout.write(f'Checked {processed} pending Ehkina summaries.')
            if not options['watch']:
                break
            sleep(6)
