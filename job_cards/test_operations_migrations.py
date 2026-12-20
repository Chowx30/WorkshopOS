from contextlib import contextmanager
from datetime import time, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from django.db import connections
from django.db.migrations.executor import MigrationExecutor
from django.db.utils import ConnectionHandler
from django.test import SimpleTestCase
from django.utils import timezone


class OperationalMigrationTests(SimpleTestCase):
    databases = {'default'}

    @contextmanager
    def disposable_connection(self, directory):
        connection = ConnectionHandler({
            'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': Path(directory) / 'schema.sqlite3'},
        })['default']
        previous = connections['default']
        connections['default'] = connection
        try:
            yield connection
        finally:
            connection.close()
            connections['default'] = previous

    def test_fresh_schema_and_populated_upgrade(self):
        for fresh in (True, False):
            with self.subTest(fresh=fresh), TemporaryDirectory(prefix='workshopos-schema-') as directory:
                with self.disposable_connection(directory) as connection:
                    self.verify_schema(connection, fresh)

    def verify_schema(self, connection, fresh):
        executor = MigrationExecutor(connection)
        current = executor.loader.graph.leaf_nodes()
        before = {}
        if not fresh:
            previous_versions = {
                'workshops': '0004_workshop_discovery_location',
                'inventory': '0001_initial',
                'job_cards': '0001_initial',
            }
            previous = [(app, previous_versions.get(app, name)) for app, name in current if app not in {'billing', 'notifications', 'workspace', 'quotations'}]
            historical = executor.migrate(previous).apps
            self.populate(historical)
            before = self.snapshots(historical)
            self.assertEqual(len(before), 15)
            executor = MigrationExecutor(connection)

        upgraded = executor.migrate(current).apps
        self.assertFalse(MigrationExecutor(connection).migration_plan(current))
        self.assertEqual(before, self.snapshots(upgraded, fields={key: list(rows[0]) for key, rows in before.items()}))
        tables = set(connection.introspection.table_names())
        self.assertTrue({'workshops_technician', 'job_cards_jobpartusage', 'job_cards_jobstockmovement', 'job_cards_jobtimelineevent',
                         'billing_invoice', 'billing_invoiceline', 'billing_payment'} <= tables)
        if not fresh:
            self.assertIsNone(upgraded.get_model('job_cards', 'JobCard').objects.get().technician_id)
            self.assertIsNone(upgraded.get_model('inventory', 'InventoryItem').objects.get().billing_unit_price)
        self.assertFalse(upgraded.get_model('job_cards', 'JobTimelineEvent').objects.exists())
        connection.check_constraints()

    def test_module_105_upgrades_populated_module_10_rows(self):
        with TemporaryDirectory(prefix='workshopos-105-schema-') as directory:
            with self.disposable_connection(directory) as connection:
                executor = MigrationExecutor(connection)
                current = executor.loader.graph.leaf_nodes()
                previous = [(app, {'billing': '0001_initial', 'job_cards': '0002_workshop_operations'}.get(app, name))
                            for app, name in current if app not in {'notifications', 'workspace', 'quotations'}]
                historical = executor.migrate(previous).apps
                self.populate(historical)
                job = historical.get_model('job_cards', 'JobCard').objects.get()
                owner = job.workshop.owner
                part = historical.get_model('inventory', 'InventoryItem').objects.get()
                technician = historical.get_model('workshops', 'Technician').objects.create(
                    workshop=job.workshop, full_name='Existing technician', phone='0000000000', specialization='engine',
                )
                job.technician = technician
                job.save(update_fields=['technician'])
                usage = historical.get_model('job_cards', 'JobPartUsage').objects.create(
                    job=job, item=part, part_name=part.part_name, part_number=part.part_number,
                    quantity=1, unit_price=Decimal('35.00'), created_by=owner,
                )
                historical.get_model('job_cards', 'JobStockMovement').objects.create(
                    usage=usage, submission_token=uuid4(), quantity_before=0, quantity_after=1, stock_after=4, actor=owner,
                )
                historical.get_model('job_cards', 'JobTimelineEvent').objects.create(job=job, kind='completed', actor=owner)
                invoice = historical.get_model('billing', 'Invoice').objects.create(
                    job=job, grand_total=Decimal('35'), subtotal=Decimal('35'), created_by=owner, issued_by=owner,
                    issued_at=timezone.now(), workshop_details={'name': 'Historic Snapshot'},
                )
                historical.get_model('billing', 'InvoiceLine').objects.create(
                    invoice=invoice, usage=usage, kind='part', description='Existing part', quantity=1, unit_price=Decimal('35'),
                )
                historical.get_model('billing', 'Payment').objects.create(
                    invoice=invoice, submission_token=uuid4(), recorded_by=owner, amount=Decimal('10'), method='cash',
                )
                before = self.snapshots(historical)
                for key in (('workshops', 'Technician'), ('billing', 'Invoice'), ('billing', 'InvoiceLine'), ('billing', 'Payment'),
                            ('job_cards', 'JobPartUsage'), ('job_cards', 'JobStockMovement'), ('job_cards', 'JobTimelineEvent')):
                    before[key] = list(historical.get_model(*key).objects.order_by('pk').values())
                current_apps = MigrationExecutor(connection).migrate(current).apps
                self.assertEqual(before, self.snapshots(current_apps, {key: list(values[0]) for key, values in before.items()}))
                saved = current_apps.get_model('billing', 'Invoice').objects.get()
                self.assertIsNone(saved.quotation_id)
                self.assertEqual((saved.footer, saved.payment_instructions), ('', ''))
                for app, model in (('quotations', 'Quotation'), ('notifications', 'Notification'), ('workspace', 'AccountPreferences'), ('workspace', 'DocumentDefaults')):
                    self.assertFalse(current_apps.get_model(app, model).objects.exists())
                connection.check_constraints()

    @staticmethod
    def snapshots(apps, fields=None):
        if fields is None:
            keys = (
                ('accounts', 'User'), ('workshops', 'Workshop'), ('workshops', 'WorkshopService'), ('workshops', 'WorkshopOperatingHours'),
                ('customers', 'WorkshopCustomer'), ('customers', 'WorkshopCustomerLinkCode'), ('vehicles', 'Vehicle'),
                ('vehicles', 'PersonalVehicle'), ('vehicles', 'PersonalVehicleAssociation'), ('bookings', 'ServiceBooking'),
                ('job_cards', 'JobCard'), ('inventory', 'InventoryItem'), ('assistant', 'ToolConfirmation'),
                ('assistant', 'AssistantConversation'), ('assistant', 'GeminiWebQuota'),
            )
            return {key: list(apps.get_model(*key).objects.order_by('pk').values()) for key in keys}
        return {key: list(apps.get_model(*key).objects.order_by('pk').values(*names)) for key, names in fields.items()}

    @staticmethod
    def populate(apps):
        def create(app, model_name, **fields):
            return apps.get_model(app, model_name).objects.create(**fields)

        now = timezone.now()
        owner = create('accounts', 'User', username='example-owner', role='workshop_admin')
        account = create('accounts', 'User', username='example-customer', role='customer')
        workshop = create('workshops', 'Workshop', owner=owner, name='Example Workshop', city='Dhaka',
                          is_discoverable=True, latitude=Decimal('23.77'), longitude=Decimal('90.40'))
        service = create('workshops', 'WorkshopService', workshop=workshop, name='Example inspection',
                         category='brakes', pricing_type='fixed', base_price=Decimal('99.99'), duration_minutes=30)
        create('workshops', 'WorkshopOperatingHours', workshop=workshop, day_of_week=1, opens_at=time(9), closes_at=time(18))
        customer = create('customers', 'WorkshopCustomer', workshop=workshop, account=account,
                          full_name='Example Customer', phone='0000000000', notes='Example notes.')
        create('customers', 'WorkshopCustomerLinkCode', workshop=workshop, customer=customer, digest='1' * 64,
               issued_at=now, expires_at=now + timedelta(days=1))
        vehicle = create('vehicles', 'Vehicle', workshop=workshop, customer=customer,
                         registration_number='FIC-001', make='Toyota', model='Corolla')
        personal = create('vehicles', 'PersonalVehicle', owner=account, registration_number='FIC-001', make='Toyota', model='Corolla')
        create('vehicles', 'PersonalVehicleAssociation', workshop=workshop, personal_vehicle=personal, workshop_vehicle=vehicle)
        job = create('job_cards', 'JobCard', workshop=workshop, customer=customer, vehicle=vehicle,
                     complaint='Example job', status='completed', completed_at=now)
        create('bookings', 'ServiceBooking', workshop=workshop, customer=account, service=service, personal_vehicle=personal,
               job_card=job, status='converted', converted_at=now, decided_at=now, appointment_at=now,
               appointment_end=now + timedelta(minutes=30), contact_name='Example Customer',
               contact_phone='0000000000', service_name=service.name, pricing_type='fixed',
               base_price=service.base_price, duration_minutes=30, complaint='Example request')
        create('inventory', 'InventoryItem', workshop=workshop, part_name='Example part', part_number='FIC-PART',
               quantity=5, unit_price=Decimal('10.01'))
        session = create('sessions', 'Session', session_key='fictional-session', session_data='unused', expire_date=now)
        create('assistant', 'AssistantConversation', session=session, user=owner, workshop=workshop,
               state={'example': 'fictional state'}, revision=3, lease=uuid4(), lease_expires_at=now)
        create('assistant', 'ToolConfirmation', user=owner, workshop=workshop, action='update_job_status',
               operation_digest='f' * 64, expires_at=now, consumed_at=now)
        create('assistant', 'GeminiWebQuota', window=now, requests=2)
