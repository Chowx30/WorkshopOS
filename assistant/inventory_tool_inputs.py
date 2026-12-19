from inventory.queries import STOCK_FILTERS
from inventory.validation import MAX_STOCK

from .input_schema import QUERY, RECORD_ID, object_schema, one_selector


# PostgreSQL stores the inventory counters in a 32-bit integer column.
STOCK = {'type': 'integer', 'minimum': 0, 'maximum': MAX_STOCK}
TEXT = {'type': 'string', 'maxLength': 100}
CURRENCY = 'BDT'
ITEM_SELECTOR = {'item_id': RECORD_ID, 'part_number': TEXT, 'query': QUERY}
EDIT_PROPERTIES = {
    'part_name': QUERY, 'part_number': TEXT, 'category': TEXT, 'brand': TEXT,
    'unit_price': {'type': 'string', 'maxLength': 64, 'description': 'Unit price in BDT as a decimal string.'},
    'reorder_level': STOCK, 'target_stock': {**STOCK, 'type': ['integer', 'null']}, 'storage_location': TEXT,
}


INVENTORY_TOOL_PARAMETERS = {
    'search_inventory': object_schema({
        **ITEM_SELECTOR, 'part_name': QUERY, 'category': TEXT, 'brand': TEXT, 'storage_location': TEXT,
        'stock_status': {'type': 'string', 'enum': list(STOCK_FILTERS)},
    }),
    'get_inventory_item': object_schema(ITEM_SELECTOR, **one_selector(ITEM_SELECTOR)),
    'count_inventory': object_schema({}),
    'get_low_stock_items': object_schema({}),
    'get_out_of_stock_items': object_schema({}),
    'create_inventory_item': object_schema(
        {**EDIT_PROPERTIES, 'description': {'type': 'string'}, 'quantity': STOCK}, required=('part_name', 'part_number'),
    ),
    'update_inventory_item': object_schema(
        {**ITEM_SELECTOR, 'changes': object_schema(EDIT_PROPERTIES, minProperties=1)},
        required=('changes',), **one_selector(ITEM_SELECTOR),
    ),
    'adjust_inventory_stock': object_schema({
        **ITEM_SELECTOR, 'direction': {'type': 'string', 'enum': ['increase', 'decrease']},
        'quantity': {**STOCK, 'minimum': 1},
    }, required=('direction', 'quantity'), **one_selector(ITEM_SELECTOR)),
}
