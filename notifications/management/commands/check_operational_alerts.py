from django.core.management.base import BaseCommand

from notifications.alerts import check_alerts
from operations.database_target import add_target_arguments, verify_target


class Command(BaseCommand):
    help = 'Expire pending quotations and record in-app overdue repair alerts.'

    def add_arguments(self, parser):
        add_target_arguments(parser, required=False)

    def handle(self, *args, **options):
        target = {name: options[name] for name in ('engine', 'name', 'host', 'port', 'role', 'allow_remote')}
        if any(target.values()):
            verify_target(**target)
        expiries, overdue = check_alerts()
        self.stdout.write(f'Checked {expiries} expiring quotations and {overdue} overdue repairs.')
