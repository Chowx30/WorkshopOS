import json
import logging
from contextlib import ExitStack
from datetime import timedelta
from types import MappingProxyType
from uuid import UUID

from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.http import Http404
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from accounts.models import User
from workshops.models import Workshop

from . import (
    billing_tools, booking_tools, customer_tools, inventory_tools, job_tools, parts_tools,
    quotation_tools, repair_tools, reporting_tools, technician_tools, vehicle_tools, workspace_tools,
)
from .customer_tool_inputs import CUSTOMER_PARAMETERS
from .input_schema import validate_arguments
from .inventory_tool_inputs import INVENTORY_TOOL_PARAMETERS
from .job_tool_inputs import JOB_TOOL_PARAMETERS
from .models import ToolConfirmation
from .results import ToolError, tool_result
from .tool_spec import Tool


logger = logging.getLogger(__name__)
CONFIRMATION_LIFETIME = timedelta(minutes=10)


LEGACY_TOOLS = MappingProxyType({
    'search_customers': Tool(customer_tools.search_customers, parameters=CUSTOMER_PARAMETERS['search_customers']),
    'get_customer_details': Tool(customer_tools.get_customer_details, parameters=CUSTOMER_PARAMETERS['get_customer_details']),
    'count_customers': Tool(customer_tools.count_customers, parameters=CUSTOMER_PARAMETERS['count_customers']),
    'create_customer': Tool(customer_tools.create_customer, customer_tools.apply_create, parameters=CUSTOMER_PARAMETERS['create_customer']),
    'update_customer': Tool(customer_tools.update_customer, customer_tools.apply_update, parameters=CUSTOMER_PARAMETERS['update_customer']),
    'search_vehicles': Tool(job_tools.search_vehicles, parameters=JOB_TOOL_PARAMETERS['search_vehicles']),
    'search_job_cards': Tool(job_tools.search_job_cards, parameters=JOB_TOOL_PARAMETERS['search_job_cards']),
    'get_job_card_details': Tool(job_tools.get_job_card_details, parameters=JOB_TOOL_PARAMETERS['get_job_card_details']),
    'count_job_cards': Tool(job_tools.count_job_cards, parameters=JOB_TOOL_PARAMETERS['count_job_cards']),
    'create_job_card': Tool(job_tools.create_job_card, job_tools.apply_create_job_card, JOB_TOOL_PARAMETERS['create_job_card']),
    'update_job_card': Tool(job_tools.update_job_card, job_tools.apply_update_job_card, JOB_TOOL_PARAMETERS['update_job_card']),
    'update_job_status': Tool(job_tools.update_job_status, job_tools.apply_update_job_status, JOB_TOOL_PARAMETERS['update_job_status']),
    'search_inventory': Tool(inventory_tools.search_inventory, parameters=INVENTORY_TOOL_PARAMETERS['search_inventory']),
    'get_inventory_item': Tool(inventory_tools.get_inventory_item, parameters=INVENTORY_TOOL_PARAMETERS['get_inventory_item']),
    'count_inventory': Tool(inventory_tools.count_inventory, parameters=INVENTORY_TOOL_PARAMETERS['count_inventory']),
    'get_low_stock_items': Tool(inventory_tools.get_low_stock_items, parameters=INVENTORY_TOOL_PARAMETERS['get_low_stock_items']),
    'get_out_of_stock_items': Tool(inventory_tools.get_out_of_stock_items, parameters=INVENTORY_TOOL_PARAMETERS['get_out_of_stock_items']),
    'create_inventory_item': Tool(inventory_tools.create_inventory_item, inventory_tools.apply_create_inventory_item, INVENTORY_TOOL_PARAMETERS['create_inventory_item']),
    'update_inventory_item': Tool(inventory_tools.update_inventory_item, inventory_tools.apply_update_inventory_item, INVENTORY_TOOL_PARAMETERS['update_inventory_item']),
    'adjust_inventory_stock': Tool(inventory_tools.adjust_inventory_stock, inventory_tools.apply_adjust_inventory_stock, INVENTORY_TOOL_PARAMETERS['adjust_inventory_stock']),
})
OPERATIONAL_GROUPS = {
    'vehicle': vehicle_tools.TOOLS, 'booking': booking_tools.TOOLS, 'technician': technician_tools.TOOLS,
    'repair': repair_tools.TOOLS, 'parts': parts_tools.TOOLS, 'invoice': billing_tools.TOOLS, 'report': reporting_tools.TOOLS,
    'quotation': quotation_tools.TOOLS, 'workspace': workspace_tools.TOOLS,
}
TOOLS = MappingProxyType({**LEGACY_TOOLS, **{name: tool for group in OPERATIONAL_GROUPS.values() for name, tool in group.items()}})


def owned_workshop(user, *, lock=False):
    forbidden = 'Only authenticated Workshop Owners may use these tools.'
    if not isinstance(user, User) or not user.is_authenticated or user.pk is None or user._state.adding:
        raise ToolError('forbidden', forbidden)
    owners = User.objects.filter(pk=user.pk, role=User.Role.WORKSHOP_ADMIN, is_active=True)
    if not owners.exists():
        raise ToolError('forbidden', forbidden)

    workshops = Workshop.objects.filter(owner_id=user.pk)
    if lock:
        # Lock the workshop first, as workshop ownership updates do.
        workshops = workshops.select_for_update(no_key=True)
    workshop = workshops.first()
    if workshop is None:
        raise ToolError('workshop_not_configured', 'Your account does not have a workshop configured.')
    if lock and not owners.select_for_update(no_key=True).exists():
        raise ToolError('forbidden', forbidden)
    return workshop


def _encode_operation(operation):
    return json.dumps(operation, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _operation_digest(encoded):
    return salted_hmac('workshopos.assistant.confirmation', encoded, algorithm='sha256').hexdigest()


def _database_error(action, error):
    logger.warning('Assistant database operation failed for %s (%s).', action, type(error).__name__)
    return tool_result(action, 'The database operation failed. Try again later.', code='database_error')


def execute_tool(user, action, arguments, *, workshop_id=None, private_payment_reference=None):
    """Run a registered tool for a user supplied by trusted Django code."""
    action = action if isinstance(action, str) and action in TOOLS else 'unknown_tool'
    try:
        workshop = owned_workshop(user)
        if workshop_id is not None and workshop.pk != workshop_id:
            raise ToolError('forbidden', 'The active workshop changed. Start a new conversation.')
        if action == 'unknown_tool':
            raise ToolError('unknown_tool', 'That tool is unavailable.')
        tool = TOOLS[action]
        # Customer tools retain their existing form validation and combined missing-field errors.
        if action not in CUSTOMER_PARAMETERS:
            validate_arguments(tool.parameters, arguments)
        if private_payment_reference is not None and action == 'record_invoice_payment':
            arguments = {**arguments, 'transaction_reference': private_payment_reference}
        outcome = tool.run(workshop, arguments)
        if tool.apply is None:
            return outcome

        grant = ToolConfirmation.objects.create(
            user_id=user.pk, workshop=workshop, action=action,
            operation_digest=_operation_digest(_encode_operation(outcome.operation)),
            expires_at=timezone.now() + CONFIRMATION_LIFETIME,
        )
        return tool_result(
            action, 'Review these details and confirm before saving.', code='confirmation_required',
            data={'preview': outcome.preview},
            confirmation={'id': str(grant.pk), 'expires_at': grant.expires_at.isoformat(), 'operation': outcome.operation},
        )
    except ToolError as error:
        return error.as_result(action)
    except ValidationError as error:
        return _validation_error(action, error)
    except (ObjectDoesNotExist, Http404, PermissionDenied):
        return tool_result(action, 'This record is no longer available.', code='not_found')
    except DatabaseError as error:
        return _database_error(action, error)


def _validation_error(action, error):
    return tool_result(action, ' '.join(error.messages), code='invalid_input',
                       field_errors=error.message_dict if hasattr(error, 'message_dict') else None)


def _confirmation_id(value):
    if isinstance(value, UUID):
        return value
    if not isinstance(value, str):
        return None
    try:
        return UUID(value)
    except ValueError:
        return None


def _approved_operation(grant, operation):
    if grant is None:
        raise ToolError('invalid_confirmation', 'This confirmation is unavailable.')
    if grant.consumed_at is not None:
        raise ToolError('confirmation_used', 'This confirmation has already been used.')
    if grant.expires_at <= timezone.now():
        raise ToolError('confirmation_expired', 'This confirmation expired. Request a new preview.')
    try:
        encoded = _encode_operation(operation) if isinstance(operation, dict) else ''
    except (TypeError, ValueError, RecursionError):
        encoded = ''
    if not encoded or not constant_time_compare(grant.operation_digest, _operation_digest(encoded)):
        raise ToolError('confirmation_mismatch', 'The operation does not match the approved preview.')
    # Execute the same data we verified, even if the caller's object changes.
    return json.loads(encoded)


def confirm_tool(user, confirmation_id, operation, *, approved=False):
    """Apply a preview after trusted Django code has verified explicit user approval."""
    return _resolve_confirmation(user, confirmation_id, operation, approved=approved)


def cancel_tool(user, confirmation_id, operation):
    """Consume a pending preview without applying its operation."""
    return _resolve_confirmation(user, confirmation_id, operation, approved=False, cancel=True)


def _resolve_confirmation(user, confirmation_id, operation, *, approved, cancel=False):
    action = 'confirm_tool'
    try:
        with ExitStack() as transaction_scope:
            try:
                transaction_scope.enter_context(transaction.atomic(durable=True))
            except RuntimeError:
                return tool_result(action, 'Confirm outside an existing transaction.', code='transaction_required')

            workshop = owned_workshop(user)
            if not cancel and approved is not True:
                raise ToolError('approval_required', 'Explicit approval is required to save these changes.')
            grant_id = _confirmation_id(confirmation_id)
            grant = ToolConfirmation.objects.select_for_update().filter(
                pk=grant_id, user_id=user.pk, workshop=workshop,
            ).first()
            if grant is not None:
                action = grant.action
            operation = _approved_operation(grant, operation)
            tool = TOOLS.get(action)
            if tool is None or tool.apply is None:
                raise ToolError('invalid_confirmation', 'This confirmation is unavailable.')

            if cancel:
                outcome = tool_result(action, 'The proposed change was canceled.', code='canceled')
            else:
                try:
                    # Keep revalidation failures from committing any part of a mutation.
                    with transaction.atomic():
                        # Bookings use booking -> personal vehicle -> workshop in the shared services.
                        if tool.prelock is not None:
                            tool.prelock(workshop, operation)
                        locked_workshop = owned_workshop(user, lock=True)
                        if locked_workshop.pk != workshop.pk:
                            raise ToolError('forbidden', 'The workshop changed. Start a new conversation.')
                        outcome = tool.apply(locked_workshop, operation)
                except ToolError as error:
                    outcome = error.as_result(action)
                except ValidationError as error:
                    outcome = _validation_error(action, error)
                except (ObjectDoesNotExist, Http404, PermissionDenied):
                    outcome = tool_result(action, 'The record changed. Request a fresh preview.', code='stale_confirmation')
            grant.consumed_at = timezone.now()
            grant.save(update_fields={'consumed_at'})
        return outcome
    except ToolError as error:
        return error.as_result(action)
    except DatabaseError as error:
        return _database_error(action, error)
