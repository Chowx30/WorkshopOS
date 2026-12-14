import json
import re
import warnings
from getpass import GetPassWarning, getpass

from django.conf import settings
from django.contrib.auth import authenticate
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError

from assistant.agent import authorized_workshop, resolve_pending, run_turn
from assistant.results import ToolError


class Command(BaseCommand):
    help = 'Try Gemini with an authenticated owner of a fictional demonstration workshop.'

    def add_arguments(self, parser):
        parser.add_argument('--username', required=True)

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError('The assistant chat is only available in local development.')
        try:
            with warnings.catch_warnings():
                warnings.simplefilter('error', GetPassWarning)
                password = getpass('Workshop Owner password: ')
        except (EOFError, KeyboardInterrupt, GetPassWarning):
            raise CommandError('A secure password prompt is required.') from None

        try:
            user = authenticate(username=options['username'], password=password)
            authorized_workshop(user)
        except ToolError as error:
            if error.code == 'forbidden':
                raise CommandError('Sign in with a valid Workshop Owner account.') from None
            raise CommandError(str(error)) from None
        except DatabaseError:
            raise CommandError('Could not verify workshop access. Check the development database.') from None
        finally:
            del password

        self.stdout.write('Use only fictional data with Gemini. Type cancel to discard a proposal or exit to end.')
        session = {}
        pending = False
        try:
            while True:
                command = input('Confirm (yes/no/cancel/exit)> ' if pending else 'WorkshopOS> ').strip()
                choice = command.lower()
                if choice == 'exit':
                    break
                if choice == 'cancel' or (pending and choice in {'yes', 'no'}):
                    reply = resolve_pending(user, session, approved=(choice == 'yes'))
                elif pending:
                    self.stdout.write('Enter yes to save or no to discard the displayed proposal.')
                    continue
                else:
                    reply = run_turn(user, session, command)
                pending = reply['preview'] is not None
                self._display(reply)
        except (EOFError, KeyboardInterrupt):
            pass
        finally:
            if pending:
                reply = resolve_pending(user, session, approved=False)
                self.stdout.write(reply['message'])
            session.clear()

    def _display(self, reply):
        for result in reply['tool_results']:
            self.stdout.write(result['message'])
            for field in ('data', 'missing_fields', 'field_errors', 'ambiguous_matches'):
                if result[field]:
                    self.stdout.write(json.dumps({field: result[field]}, indent=2, default=str))
        message = re.sub(r'[\x00-\x08\x0b-\x1f\x7f-\x9f]', '', reply['message'])
        self.stdout.write(message)
        if reply['preview'] is not None:
            self.stdout.write(json.dumps(reply['preview'], indent=2, default=str))
