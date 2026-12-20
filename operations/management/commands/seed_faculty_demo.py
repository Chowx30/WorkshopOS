import json
import os
import stat

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError
from django.views.decorators.debug import sensitive_variables

from accounts.models import User
from operations.database_target import add_target_arguments, verify_target
from operations.demo_data import ACCOUNTS, DATASET, dataset_status, seed_dataset
from operations.models import DemoDataset


@sensitive_variables('credentials')
def load_passwords(path):
    if not path:
        raise CommandError('Provide --password-file pointing to a protected JSON document for a new dataset.')
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor) as handle:
            metadata = os.fstat(handle.fileno())
            if (not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & 0o077 or metadata.st_uid != os.geteuid()
                    or metadata.st_size > 8192):
                raise CommandError('Use a small regular password file owned by you with mode 0600 or 0400.')
            credentials = json.loads(handle.read(8193))
    except (OSError, UnicodeError, ValueError):
        raise CommandError('The protected password file could not be read.') from None
    if (not isinstance(credentials, dict) or credentials.keys() != ACCOUNTS.keys()
            or any(not isinstance(value, str) or not 16 <= len(value) <= 128 for value in credentials.values())
            or len(set(credentials.values())) != len(ACCOUNTS)):
        raise CommandError('Provide a different password of at least 16 characters for each demo account.')
    for key, (username, role, first, last) in ACCOUNTS.items():
        try:
            validate_password(credentials[key], User(username=username, role=role, first_name=first, last_name=last))
        except ValidationError:
            raise CommandError('One or more demo passwords did not pass Django password validation.') from None
    return credentials


class Command(BaseCommand):
    help = 'Check or seed a fixed fictional workshop dataset on an explicitly verified database.'

    def add_arguments(self, parser):
        add_target_arguments(parser)
        mode = parser.add_mutually_exclusive_group(required=True)
        mode.add_argument('--dry-run', action='store_true')
        mode.add_argument('--apply', action='store_true')
        parser.add_argument('--password-file', help='Owner-only JSON file. Passwords are never printed.')

    @sensitive_variables('credentials')
    def handle(self, *args, **options):
        verify_target(**{name: options[name] for name in ('engine', 'name', 'host', 'port', 'role', 'allow_remote')})
        try:
            state = DemoDataset.objects.filter(pk=DATASET).first()
            existing = dataset_status(state) == 'existing'
            if options['dry_run']:
                detail = 'already exists' if existing else 'is available for seeding (four accounts and two workshops)'
                self.stdout.write(f'Dry run passed. The fictional dataset {detail}.')
                return
            if existing:
                result = 'existing'
            else:
                credentials = load_passwords(options['password_file'])
                result, state = seed_dataset(credentials)
        except ValidationError as error:
            raise CommandError(' '.join(error.messages)) from None
        except DatabaseError:
            raise CommandError('Demo seed could not complete. Confirm migrations and inspect the target before retrying.') from None
        self.stdout.write('Fictional dataset created.' if result == 'created' else 'Fictional dataset already present. No changes made.')
        self.stdout.write('Fictional workshop IDs for explicit Ask AI opt-in: ' + ','.join(map(str, state.workshop_ids)))
