from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.contrib.sessions.models import Session
from django.db import connections
from django.db.utils import ConnectionHandler
from django.test.runner import DiscoverRunner

from assistant.models import AssistantConversation, GeminiWebQuota, ToolConfirmation
from billing.models import Invoice, InvoiceLine, Payment
from bookings.models import ServiceBooking
from customers.models import AccountLinkQuota, WorkshopCustomer, WorkshopCustomerLinkCode
from inventory.models import InventoryItem
from job_cards.models import JobCard, JobPartUsage, JobStockMovement, JobTimelineEvent
from notifications.models import Notification
from operations.models import DemoDataset, RequestLimit
from quotations.models import Quotation, QuotationLine
from workspace.models import AccountPreferences, DocumentDefaults
from vehicles.models import PersonalVehicle, PersonalVehicleAssociation, Vehicle
from workshops.models import Technician, Workshop, WorkshopOperatingHours, WorkshopService


class AuthenticationTestRunner(DiscoverRunner):
    """Run application tests in memory without Supabase or migration commands."""

    def setup_databases(self, **kwargs):
        original_connection = connections['default']
        # Replace only the test connection; leave the project's PostgreSQL settings intact.
        connection = ConnectionHandler({
            'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'},
        })['default']
        connections['default'] = connection
        try:
            # Build the related model tables directly, without applying any migrations.
            with connection.schema_editor() as editor:
                for model in (
                    ContentType, Permission, Group, get_user_model(), LogEntry, Session, Workshop,
                    WorkshopService, WorkshopOperatingHours, Technician,
                    WorkshopCustomer, InventoryItem, Vehicle, JobCard, ToolConfirmation,
                    AssistantConversation, GeminiWebQuota,
                    WorkshopCustomerLinkCode, AccountLinkQuota, PersonalVehicle, PersonalVehicleAssociation,
                    ServiceBooking, JobTimelineEvent, JobPartUsage, JobStockMovement, Quotation, QuotationLine,
                    Invoice, InvoiceLine, Payment, AccountPreferences, DocumentDefaults, Notification, DemoDataset, RequestLimit,
                ):
                    editor.create_model(model)
        except Exception:
            connection.close()
            connections['default'] = original_connection
            raise
        return original_connection

    def teardown_databases(self, old_config, **kwargs):
        connections['default'].close()
        connections['default'] = old_config
