from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.contrib.sessions.models import Session
from django.db import connections
from django.db.utils import ConnectionHandler
from django.test.runner import DiscoverRunner


class AuthenticationTestRunner(DiscoverRunner):
    """Run accounts tests in memory without connecting to Supabase or running migrations."""

    def setup_databases(self, **kwargs):
        original_connection = connections['default']
        # Replace only the test connection; leave the project's PostgreSQL settings intact.
        connection = ConnectionHandler({
            'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'},
        })['default']
        connections['default'] = connection
        try:
            # Build only the existing authentication tables directly, without migration commands.
            with connection.schema_editor() as editor:
                for model in (ContentType, Permission, Group, get_user_model(), Session):
                    editor.create_model(model)
        except Exception:
            connection.close()
            connections['default'] = original_connection
            raise
        return original_connection

    def teardown_databases(self, old_config, **kwargs):
        connections['default'].close()
        connections['default'] = old_config
