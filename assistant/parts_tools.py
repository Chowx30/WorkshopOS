import re
from uuid import uuid4

from billing.models import Invoice
from inventory.queries import lock_inventory_rows
from inventory.validation import MAX_STOCK
from job_cards.models import JobStockMovement
from job_cards.operations import lock_owned_job, part_usage_total, plan_part_quantity, set_job_part_quantity
from job_cards.queries import workshop_jobs

from .input_schema import QUERY, RECORD_ID
from .inventory_tools import _inventory, _item_record, _select_item
from .job_tool_inputs import JOB_SELECTOR
from .job_tools import _job_option, _jobs, _select_job
from .operation_helpers import check_snapshot, enum, integer, listed, local_stamp, money, parse_money, spec
from .results import PreparedWrite, ToolError, tool_result


ITEM_SELECTOR = {'item_id': RECORD_ID, 'part_number': QUERY, 'item_query': QUERY}


def _item(workshop, arguments, *, lock=False):
    rows = _inventory(workshop)
    if lock:
        rows = lock_inventory_rows(rows)
    selection = {('query' if key == 'item_query' else key): arguments[key] for key in ITEM_SELECTOR if key in arguments}
    try:
        return _select_item(rows, selection)
    except ToolError as error:
        query = selection.get('query', '')
        # Recognize common spoken plurals after the literal part search found no match.
        singular = re.sub(r'\b(filters|pads|plugs|belts|hoses|bulbs|bearings|wipers)$', lambda match: match[1][:-1], query, flags=re.I)
        if error.code != 'not_found' or singular == query:
            raise
        return _select_item(rows, {'query': singular})


def _usage_rows(job):
    return job.part_usages.filter(item__workshop_id=job.workshop_id)


def _usage(usage):
    return {'item_id': usage.item_id, 'part_name': usage.part_name, 'part_number': usage.part_number,
            'quantity': usage.quantity, 'billing_unit_price': money(usage.unit_price), 'line_total': money(usage.total)}


def get_job_parts(workshop, arguments):
    job = _select_job(_jobs(workshop), arguments)
    rows = _usage_rows(job).filter(quantity__gt=0)
    result = listed('get_job_parts', rows, _usage, 'issued parts')
    result['data'].update(job_card=_job_option(job), parts_total=money(part_usage_total(rows)), currency='BDT')
    return result


def _snapshot(job, item, quantity):
    if Invoice.objects.filter(job=job, issued_at__isnull=False).exists():
        raise ToolError('invalid_input', 'Parts are locked because the invoice has been issued.')
    all_usages = list(_usage_rows(job))
    usage = next((row for row in all_usages if row.item_id == item.pk), None)
    if usage is None and item.billing_unit_price is None and quantity:
        raise ToolError('billing_price_required', 'This part needs a customer billing price. Request a separate billing price change first.',
                        data={'item': _item_record(item)})
    before, stock_after, unit_price = plan_part_quantity(item, usage, quantity)
    total = part_usage_total([row for row in all_usages if row.item_id != item.pk]) + quantity * (unit_price or 0)
    return {
        'job_card': _job_option(job), 'item_id': item.pk, 'part_name': usage.part_name if usage else item.part_name,
        'part_number': usage.part_number if usage else item.part_number,
        'issued_before': before, 'issued_after': quantity, 'current_stock': item.quantity, 'stock_after': stock_after,
        'billing_unit_price': money(unit_price), 'parts_total': money(total), 'currency': 'BDT',
        'stock_revision': usage.movements.values_list('pk', flat=True).first() if usage else None,
    }


def prepare_parts(workshop, arguments):
    job = _select_job(_jobs(workshop), {key: value for key, value in arguments.items() if key in JOB_SELECTOR})
    item = _item(workshop, arguments)
    current = _usage_rows(job).filter(item=item).values_list('quantity', flat=True).first() or 0
    mode, amount = arguments['mode'], arguments['quantity']
    if mode != 'set' and not amount:
        raise ToolError('invalid_input', 'Enter a positive quantity to issue or return.')
    proposed = current + amount if mode == 'add' else current - amount if mode == 'return' else amount
    if proposed < 0:
        raise ToolError('invalid_input', 'The return exceeds the quantity issued to this job.')
    if proposed == current:
        raise ToolError('no_changes', 'The job already has that parts quantity.')
    if proposed > current:
        from quotations.services import require_repair_approval
        require_repair_approval(job)
    snapshot = _snapshot(job, item, proposed)
    check_snapshot(snapshot['issued_before'], current)
    preview = {key: value for key, value in snapshot.items() if key not in ('item_id', 'stock_revision')}
    return PreparedWrite({'before': snapshot, 'token': str(uuid4())}, preview)


def apply_parts(workshop, operation):
    before = operation['before']
    job = lock_owned_job(workshop.owner, before['job_card']['id'])
    item = _item(workshop, {'item_id': before['item_id']}, lock=True)
    current = _snapshot(job, item, before['issued_after'])
    check_snapshot(current, before)
    set_job_part_quantity(workshop.owner, job.pk, item_id=item.pk, quantity=before['issued_after'],
                          revision=before['stock_revision'] or 0, token=operation['token'])
    result = get_job_parts(workshop, {'job_id': job.pk})
    result.update(action='set_job_parts', message='Job parts and inventory quantities updated.')
    item.refresh_from_db(fields=['quantity'])
    result['data']['item'] = _item_record(item)
    return result


def get_movements(workshop, arguments):
    rows = JobStockMovement.objects.filter(usage__job__in=workshop_jobs(workshop), usage__item__workshop=workshop)
    if 'job_id' in arguments:
        rows = rows.filter(usage__job_id=arguments['job_id'])
    if ITEM_SELECTOR.keys() & arguments.keys():
        rows = rows.filter(usage__item=_item(workshop, arguments))
    rows = rows.select_related('usage__job', 'usage__item')
    return listed('get_stock_movements', rows, lambda movement: {
        'job_reference': movement.usage.job.reference, 'part_name': movement.usage.part_name,
        'part_number': movement.usage.part_number, 'issued_before': movement.quantity_before,
        'issued_after': movement.quantity_after, 'stock_after': movement.stock_after, 'event_at': local_stamp(movement.created_at),
    }, 'job stock movements')


def prepare_billing_price(workshop, arguments):
    item = _item(workshop, arguments)
    field = item._meta.get_field('billing_unit_price')
    price = field.clean(parse_money(arguments['billing_unit_price']), item)
    if item.billing_unit_price == price:
        raise ToolError('no_changes', 'The part already has this customer billing price.')
    selection = {'id': item.pk, 'part_name': item.part_name, 'part_number': item.part_number,
                 'billing_unit_price': money(item.billing_unit_price)}
    return PreparedWrite({'item': selection, 'proposed': money(price)},
                         {'item': selection, 'new_billing_unit_price': money(price), 'currency': 'BDT',
                          'billing_rule': 'This is the customer billing price for future first issues.'})


def apply_billing_price(workshop, operation):
    item = _item(workshop, {'item_id': operation['item']['id']}, lock=True)
    current = prepare_billing_price(workshop, {'item_id': item.pk, 'billing_unit_price': operation['proposed']})
    check_snapshot(current.operation, operation)
    item.billing_unit_price = parse_money(operation['proposed'])
    item.save(update_fields=['billing_unit_price', 'updated_at'])
    return tool_result('set_part_billing_price', 'Customer billing price updated.',
                       data={'item': {**_item_record(item), 'billing_unit_price': money(item.billing_unit_price)}})


TOOLS = {
    'get_job_parts': spec(get_job_parts, 'List parts already issued on one job and its current parts cost in BDT.', JOB_SELECTOR),
    'set_job_parts': spec(prepare_parts, 'Propose issuing, returning or correcting one part. add increases issued quantity, set specifies its final quantity, return decreases it. Supply one job and one part selector.',
                          {**JOB_SELECTOR, **ITEM_SELECTOR, 'mode': enum(('add', 'set', 'return')), 'quantity': integer(0, MAX_STOCK)},
                          ('mode', 'quantity'), apply=apply_parts),
    'get_stock_movements': spec(get_movements, 'List recent job stock issues and returns, optionally for a single job or item.',
                                {'job_id': RECORD_ID, **ITEM_SELECTOR}),
    'set_part_billing_price': spec(prepare_billing_price, 'Set the distinct customer BDT price before issuing an unpriced item on a Job Card.',
                                   {**ITEM_SELECTOR, 'billing_unit_price': {'type': 'string', 'maxLength': 16}},
                                   ('billing_unit_price',), apply=apply_billing_price),
}
