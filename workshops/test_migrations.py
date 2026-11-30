from contextlib import contextmanager

from django.conf import settings
from django.db import IntegrityError, connections
from django.db.migrations.loader import MigrationLoader
from django.db.utils import ConnectionHandler
from django.test import SimpleTestCase


class WorkshopOwnerMigrationTests(SimpleTestCase):
    databases = {'default'}

    @contextmanager
    def original_workshop_database(self):
        original_connection = connections['default']
        # Use a separate in-memory connection so schema tests cannot touch real records.
        connection = ConnectionHandler({
            'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'},
        })['default']
        connections['default'] = connection
        try:
            loader = MigrationLoader(None)
            before = loader.project_state([('workshops', '0001_initial')])
            migration = loader.disk_migrations[('workshops', '0002_alter_workshop_owner')]
            after = migration.mutate_state(before)
            old_user = before.apps.get_model(settings.AUTH_USER_MODEL)
            old_workshop = before.apps.get_model('workshops', 'Workshop')
            # Rebuild the original schema directly without running migration commands.
            with connection.schema_editor() as editor:
                for model in (
                    before.apps.get_model('contenttypes', 'ContentType'),
                    before.apps.get_model('auth', 'Permission'),
                    before.apps.get_model('auth', 'Group'),
                    old_user,
                    old_workshop,
                ):
                    editor.create_model(model)
            yield connection, migration, before, after, old_user, old_workshop
        finally:
            connection.close()
            connections['default'] = original_connection

    def alter_owner(self, connection, migration, before, after):
        # Exercise only the generated schema change on disposable SQLite tables.
        with connection.schema_editor() as editor:
            for operation in migration.operations:
                operation.database_forwards('workshops', editor, before, after)

    def test_owner_migration_preserves_every_workshop_field_and_adds_uniqueness(self):
        with self.original_workshop_database() as database:
            connection, migration, before, after, old_user, old_workshop = database
            first_owner = old_user.objects.create(username='migration-owner', role='workshop_admin')
            second_owner = old_user.objects.create(username='other-migration-owner', role='workshop_admin')
            old_workshop.objects.create(
                owner=first_owner, name='Shared workshop name',
                description='Keep this description.', phone='+880 1712-345678',
                email='service@example.com', address='12 Main Road\nGround floor',
                area='Mirpur', city='Dhaka', is_active=False,
            )
            old_workshop.objects.create(owner=second_owner, name='Shared workshop name')
            original_records = list(old_workshop.objects.order_by('pk').values())

            self.alter_owner(connection, migration, before, after)

            workshop = after.apps.get_model('workshops', 'Workshop')
            self.assertEqual(list(workshop.objects.order_by('pk').values()), original_records)
            with connection.cursor() as cursor:
                constraints = connection.introspection.get_constraints(cursor, workshop._meta.db_table)
            self.assertTrue(any(
                constraint['unique'] and constraint['columns'] == ['owner_id']
                for constraint in constraints.values()
            ))
            with self.assertRaises(IntegrityError):
                workshop.objects.create(owner_id=first_owner.pk, name='Duplicate ownership')
            self.assertEqual(list(workshop.objects.order_by('pk').values()), original_records)

    def test_owner_migration_rejects_duplicate_owners_without_losing_records(self):
        with self.original_workshop_database() as database:
            connection, migration, before, after, old_user, old_workshop = database
            owner = old_user.objects.create(username='duplicate-migration-owner', role='workshop_admin')
            old_workshop.objects.create(owner=owner, name='First existing workshop')
            old_workshop.objects.create(owner=owner, name='Second existing workshop')
            original_records = list(old_workshop.objects.order_by('pk').values())

            with self.assertRaises(IntegrityError):
                self.alter_owner(connection, migration, before, after)

            self.assertEqual(list(old_workshop.objects.order_by('pk').values()), original_records)
