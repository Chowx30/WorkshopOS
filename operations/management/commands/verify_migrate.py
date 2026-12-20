from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError

from operations.database_target import add_target_arguments, verify_target


class Command(BaseCommand):
    help = 'Verify the explicit database target, then show or apply the migration plan.'

    def add_arguments(self, parser):
        add_target_arguments(parser)
        parser.add_argument('--apply', action='store_true', help='Apply migrations after target verification.')

    def handle(self, *args, **options):
        verify_target(**{name: options[name] for name in ('engine', 'name', 'host', 'port', 'role', 'allow_remote')})
        self.stdout.write('Database target verified.')
        try:
            call_command('migrate', database='default', interactive=False, plan=not options['apply'],
                         verbosity=options['verbosity'], stdout=self.stdout, stderr=self.stderr)
        except DatabaseError:
            raise CommandError('Migration failed on the verified target. Review migration status and the backup before retrying.') from None
