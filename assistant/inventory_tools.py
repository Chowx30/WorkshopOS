from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.db.models import Count, Q, Sum

from inventory.forms import InventoryItemForm
from inventory.models import InventoryItem
from inventory.queries import STOCK_FILTERS, filter_inventory, inventory_search, lock_inventory_rows, matching_part_number
from inventory.validation import DUPLICATE_PART_NUMBER, is_part_number_conflict

from .input_schema import MAX_ID, MAX_MATCHES
from .inventory_tool_inputs import CURRENCY, ITEM_SELECTOR, MAX_STOCK
from .results import PreparedWrite, ToolError, tool_result


# Keep existing assistant results and approved writes compatible with stored confirmations.
ITEM_FIELDS = tuple(field for field in InventoryItemForm.Meta.fields if field != 'billing_unit_price')


def _inventory(workshop):
    return InventoryItem.objects.filter(workshop=workshop)


def _fields(item, names):
    result = {}
    for name in names:
        value = getattr(item, name)
        result[name] = format(value, '.2f') if isinstance(value, Decimal) else value
    return result


def _item_record(item):
    return {
        'id': item.pk, **_fields(item, ITEM_FIELDS), 'currency': CURRENCY,
        'stock_status': item.stock_status, 'stock_status_code': item.stock_status_code,
    }


def _matching_query(inventory, query):
    match = inventory_search(query) | Q(storage_location__icontains=query)
    if query.isascii() and query.isdecimal() and 1 <= int(query) <= MAX_ID:
        match |= Q(pk=int(query))
    return inventory.filter(match)


def _bounded(inventory):
    rows = list(inventory[:MAX_MATCHES + 1])
    return rows[:MAX_MATCHES], len(rows) > MAX_MATCHES


def search_inventory(workshop, arguments):
    inventory = _inventory(workshop)
    if 'item_id' in arguments:
        inventory = inventory.filter(pk=arguments['item_id'])
    if part_number := arguments.get('part_number', '').strip():
        inventory = matching_part_number(inventory, part_number)
    if query := arguments.get('query', '').strip():
        inventory = _matching_query(inventory, query)
    for field, match in (('part_name', 'icontains'), ('category', 'iexact'), ('brand', 'iexact'), ('storage_location', 'iexact')):
        if value := arguments.get(field, '').strip():
            inventory = inventory.filter(**{f'{field}__{match}': value})
    inventory = filter_inventory(inventory, {'status': arguments.get('stock_status')})
    rows, has_more = _bounded(inventory)
    options = [_item_record(item) for item in rows]
    if not options:
        message = 'No inventory items matched in your workshop.'
    elif len(options) == 1:
        message = 'Found one matching inventory item.'
    else:
        message = 'Multiple inventory items matched. Use an item ID to select one.'
    return tool_result('search_inventory', message, data={'matches': options, 'has_more': has_more},
                       ambiguous_matches=options if len(options) > 1 else ())


def _get_item(inventory, item_id):
    item = inventory.filter(pk=item_id).first()
    if item is None:
        raise ToolError('not_found', 'No inventory item matched in your workshop.')
    return item


def _select_item(inventory, arguments):
    selectors = ITEM_SELECTOR.keys() & arguments.keys()
    if len(selectors) > 1:
        raise ToolError('invalid_input', 'Use one of item ID, part number, or query.',
                        field_errors={field: ['Choose one selector.'] for field in selectors})
    if not selectors:
        raise ToolError('missing_fields', 'Provide an item ID, part number, or query.', missing_fields=['item_id'])
    field = selectors.pop()
    if field == 'item_id':
        return _get_item(inventory, arguments[field])
    value = arguments[field].strip()
    if not value:
        raise ToolError('missing_fields', 'Enter a value for the item selector.', missing_fields=[field])
    matches = matching_part_number(inventory, value) if field == 'part_number' else _matching_query(inventory, value)
    rows, has_more = _bounded(matches)
    if not rows:
        raise ToolError('not_found', 'No inventory item matched in your workshop.')
    if len(rows) > 1:
        raise ToolError('ambiguous', 'Multiple inventory items matched. Choose an item ID.',
                        ambiguous_matches=[_item_record(row) for row in rows], data={'has_more': has_more})
    return rows[0]


def get_inventory_item(workshop, arguments):
    item = _select_item(_inventory(workshop), arguments)
    return tool_result('get_inventory_item', 'Inventory item found.', data={'item': _item_record(item)})


def count_inventory(workshop, arguments):
    counts = _inventory(workshop).aggregate(
        total_items=Count('pk'), total_units=Sum('quantity', default=0),
        **{status: Count('pk', filter=condition) for status, condition in STOCK_FILTERS.items()},
    )
    return tool_result('count_inventory', 'Counted the workshop’s inventory items and units.', data={'counts': counts})


def _stock_list(workshop, status, action, message):
    inventory = filter_inventory(_inventory(workshop), {'status': status})
    rows, has_more = _bounded(inventory)
    return tool_result(action, message if rows else 'No items have this stock status.',
                       data={'matches': [_item_record(item) for item in rows], 'has_more': has_more})


def get_low_stock_items(workshop, arguments):
    return _stock_list(workshop, 'low_stock', 'get_low_stock_items', 'Found items at or below their reorder level with stock remaining.')


def get_out_of_stock_items(workshop, arguments):
    return _stock_list(workshop, 'out_of_stock', 'get_out_of_stock_items', 'Found items with zero available stock.')


def _duplicate_error(existing=None):
    data = {'existing_item': _item_record(existing)} if existing is not None else {}
    return ToolError('duplicate_part_number', DUPLICATE_PART_NUMBER, field_errors={'part_number': [DUPLICATE_PART_NUMBER]}, data=data)


def _check_part_number(item):
    matches = matching_part_number(_inventory(item.workshop_id), item.part_number)
    if item.pk is not None:
        matches = matches.exclude(pk=item.pk)
    if existing := matches.first():
        raise _duplicate_error(existing)


def _validate_item(item, values, *, partial=False):
    original = {field: getattr(item, field) for field in ITEM_FIELDS} if partial else {
        field: getattr(item, field) for field in ('quantity', 'reorder_level', 'unit_price')
    }
    form = InventoryItemForm({**original, **values}, instance=item)
    if not form.is_valid():
        missing = [field for field, errors in form.errors.as_data().items() if any(error.code == 'required' for error in errors)]
        raise ToolError('missing_fields' if missing else 'invalid_input', 'Check the inventory item details.', missing_fields=missing,
                        field_errors={field: list(errors) for field, errors in form.errors.items()})

    if partial:
        # Keep stored values outside the approved changes even if the form normalizes them.
        for field in original.keys() - values.keys():
            setattr(item, field, original[field])
    _check_part_number(item)
    try:
        item.full_clean()
    except ValidationError as error:
        _check_part_number(item)
        raise ToolError('invalid_input', 'Check the inventory item details.', field_errors=error.message_dict) from error
    return _fields(item, values if partial else ITEM_FIELDS)


def _save_item(item, **kwargs):
    try:
        item.save(**kwargs)
    except IntegrityError as error:
        if not is_part_number_conflict(error):
            raise
        # The confirmation executor rolls back its savepoint before returning this error.
        raise _duplicate_error() from error


def create_inventory_item(workshop, arguments):
    item = InventoryItem(workshop=workshop)
    fields = _validate_item(item, arguments)
    return PreparedWrite({'fields': fields}, {'item': _item_record(item)})


def apply_create_inventory_item(workshop, operation):
    item = InventoryItem(workshop=workshop)
    if _validate_item(item, operation['fields']) != operation['fields']:
        raise ToolError('stale_confirmation', 'The validated item details changed. Request a new preview.')
    _save_item(item)
    return tool_result('create_inventory_item', 'Inventory item created.', data={'item': _item_record(item)})


def update_inventory_item(workshop, arguments):
    item = _select_item(_inventory(workshop), arguments)
    requested = arguments['changes']
    part_number = item.part_number
    original = _fields(item, requested)
    fields = _validate_item(item, requested, partial=True)
    changes = {name: value for name, value in fields.items() if original[name] != value}
    if not changes:
        raise ToolError('no_changes', 'The inventory item already has those details.')
    before = {name: original[name] for name in changes}
    return PreparedWrite({'item_id': item.pk, 'before': {'part_number': part_number, **before}, 'changes': changes}, {
        'item': _item_record(item), 'before': before, 'changes': changes,
    })


def _locked_item(workshop, operation):
    item = _get_item(lock_inventory_rows(_inventory(workshop)), operation['item_id'])
    if _fields(item, operation['before']) != operation['before']:
        raise ToolError('stale_confirmation', 'The item changed after the preview. Request a new preview.')
    return item


def apply_update_inventory_item(workshop, operation):
    item = _locked_item(workshop, operation)
    changes = operation['changes']
    if _validate_item(item, changes, partial=True) != changes:
        raise ToolError('stale_confirmation', 'The validated item details changed. Request a new preview.')
    _save_item(item, update_fields={*changes, 'updated_at'})
    return tool_result('update_inventory_item', 'Inventory item updated.', data={'item': _item_record(item)})


def _stock_change(item, direction, amount):
    current = item.quantity
    proposed = current + amount if direction == 'increase' else current - amount
    if proposed < 0:
        raise ToolError('insufficient_stock', 'There is not enough stock for this decrease.',
                        field_errors={'quantity': ['Enter a quantity no greater than the available stock.']}, data={'current_stock': current})
    if proposed > MAX_STOCK:
        raise ToolError('invalid_input', 'The proposed stock is too high.', field_errors={'quantity': ['Enter a smaller increase.']})
    item.quantity = proposed
    return {
        'part_name': item.part_name, 'part_number': item.part_number, 'current_stock': current,
        'direction': direction, 'adjustment_quantity': amount, 'proposed_stock': proposed,
        'resulting_stock_status': item.stock_status, 'resulting_stock_status_code': item.stock_status_code,
    }


def adjust_inventory_stock(workshop, arguments):
    item = _select_item(_inventory(workshop), arguments)
    before = _fields(item, ('part_number', 'quantity', 'reorder_level'))
    preview = _stock_change(item, arguments['direction'], arguments['quantity'])
    return PreparedWrite({
        'item_id': item.pk, 'before': before, 'direction': arguments['direction'], 'quantity': arguments['quantity'],
        'proposed_stock': preview['proposed_stock'], 'resulting_stock_status_code': preview['resulting_stock_status_code'],
    }, {'item_id': item.pk, **preview})


def apply_adjust_inventory_stock(workshop, operation):
    item = _locked_item(workshop, operation)
    adjustment = _stock_change(item, operation['direction'], operation['quantity'])
    if any(adjustment[key] != operation[key] for key in ('proposed_stock', 'resulting_stock_status_code')):
        raise ToolError('stale_confirmation', 'The proposed stock changed. Request a new preview.')
    item.save(update_fields={'quantity', 'updated_at'})
    return tool_result('adjust_inventory_stock', 'Inventory stock adjusted.', data={'item': _item_record(item), 'adjustment': adjustment})
