from quotations.models import Quotation, QuotationLine
from quotations.queries import apply_status, owner_quotes, search_quotes
from quotations.services import clean_lines, convert_quote, create_quote, preview_quote, save_draft, send_quote
from billing.services import MAX_TOTAL, invoice_preview

from .billing_tools import invoice_details
from .input_schema import QUERY, RECORD_ID, object_schema
from .job_tool_inputs import JOB_SELECTOR
from .job_tools import _job_option, _jobs, _select_job
from .operation_helpers import DATE_RANGE, MONEY, check_snapshot, date_filter, enum, integer, listed, local_stamp, money, parse_money, pick, selectors, spec
from .results import PreparedWrite, ToolError, tool_result


SELECTOR = selectors('quotation_id')
FILTERS = {'query': QUERY, 'status': enum(Quotation.Status.values), **DATE_RANGE}
LINE = {
    'kind': enum(QuotationLine.Kind.values), 'description': QUERY, 'quantity': integer(1, 2_147_483_647),
    'item_id': RECORD_ID, 'unit_price': MONEY,
}


def rows(workshop):
    return owner_quotes(workshop).select_related('job__customer', 'job__workshop', 'job__vehicle')


def quote_record(quote):
    document = quote.document
    return {
        'id': quote.pk, 'reference': quote.reference, 'revision': quote.revision, 'status': quote.effective_status,
        'status_label': quote.effective_status.label, 'job_reference': quote.job.reference,
        'customer_name': document.get('customer_details', {}).get('full_name', quote.job.customer.full_name),
        'registration_number': document.get('vehicle_details', {}).get('registration_number', quote.job.vehicle.registration_number),
        'total': money(quote.total), 'expires_at': local_stamp(quote.expires_at), 'currency': 'BDT',
    }


def details(quote):
    return {**quote_record(quote), 'discount': money(quote.discount), 'subtotal': money(quote.subtotal),
            'remarks': quote.remarks, 'terms': quote.terms, 'validity_days': quote.validity_days,
            'lines': [{'charge_type': line.get_kind_display(), 'description': line.description, 'quantity': line.quantity,
                       'unit_price': money(line.unit_price), 'line_total': money(line.total)} for line in quote.lines.all()]}


def _filtered(workshop, arguments):
    found = search_quotes(apply_status(rows(workshop), arguments.get('status')), arguments.get('query'))
    return date_filter(found, 'created_at', arguments)


def search(workshop, arguments):
    return listed('search_quotations', _filtered(workshop, arguments), quote_record, 'quotations', ambiguous=True)


def count(workshop, arguments):
    total = _filtered(workshop, arguments).count()
    message = f'{total} awaiting approval' if arguments.get('status') == Quotation.Status.SENT else f'{total} quotations match.'
    return tool_result('count_quotations', message, data={'count': total})


def _get(workshop, arguments):
    return pick(rows(workshop), arguments, 'quotation_id', 'quotation', quote_record, search=search_quotes)


def get(workshop, arguments):
    return tool_result('get_quotation_details', 'The quotation and its charges are on screen.', data={'quotation': details(_get(workshop, arguments))})


def prepare_create(workshop, arguments):
    job = _select_job(_jobs(workshop), arguments)
    if job.quotations.exists():
        raise ToolError('no_changes', 'This job already has a quotation. Open its draft or prepare a revision.')
    return PreparedWrite({'job': _job_option(job)}, {'job_card': _job_option(job), 'action': 'Create quotation draft'})


def apply_create(workshop, operation):
    job = _select_job(_jobs(workshop), {'job_id': operation['job']['id']})
    check_snapshot(_job_option(job), operation['job'])
    quote, created = create_quote(workshop.owner, job.pk)
    if not created:
        raise ToolError('stale_confirmation', 'A quotation draft already exists for this job.')
    return tool_result('create_quotation_draft', 'Quotation draft created.', data={'quotation': details(quote)})


def _prepare_edit(workshop, arguments, action):
    quote = _get(workshop, arguments)
    if quote.status != Quotation.Status.DRAFT:
        raise ToolError('invalid_input', 'Only a draft may be edited. Prepare a revision first.')
    charges = [{'kind': line.kind, 'description': line.description, 'quantity': line.quantity, 'unit_price': line.unit_price,
                'item_id': line.item_id} for line in quote.lines.all()]
    discount = quote.discount
    if action == 'add_quotation_line':
        line = arguments['charge']
        charges.append({**line, 'quantity': line.get('quantity', 1),
                        'unit_price': parse_money(line['unit_price']) if 'unit_price' in line else None})
    else:
        discount = parse_money(arguments['discount'])
    cleaned = clean_lines(quote, charges)
    subtotal = sum((line.total for line in cleaned), quote.subtotal * 0)
    if subtotal > MAX_TOTAL or discount > subtotal:
        raise ToolError('invalid_input', 'The discount or quotation subtotal exceeds the allowed amount.')
    proposed = {'discount': money(discount), 'total': money(subtotal - discount),
                'line_items': [{'description': line.description, 'quantity': line.quantity, 'unit_price': money(line.unit_price),
                                'charge_type': line.get_kind_display(), 'part_number': line.part_number} for line in cleaned]}
    return PreparedWrite(
        {'pk': quote.pk, 'token': preview_quote(quote)['revision_token'], 'action': action, 'discount': money(discount),
         'charges': [dict(row, unit_price=money(row['unit_price'])) for row in charges], 'line_preview': proposed},
        {'quotation': details(quote), 'proposed': proposed},
    )


def prepare_add(workshop, arguments):
    return _prepare_edit(workshop, arguments, 'add_quotation_line')


def prepare_discount(workshop, arguments):
    return _prepare_edit(workshop, arguments, 'set_quotation_discount')


def apply_edit(workshop, operation):
    quote = _get(workshop, {'quotation_id': operation['pk']})
    if operation['action'] == 'add_quotation_line':
        from job_cards.operations import lock_owned_job
        lock_owned_job(workshop.owner, quote.job_id)
        from inventory.queries import lock_inventory_rows
        lock_inventory_rows(workshop.inventory_items.filter(pk=operation['charges'][-1].get('item_id'))).first()
        # Rebuild displayed part defaults under the inventory lock before applying.
        requested = operation['charges'][-1]
        arguments = {'quotation_id': quote.pk, 'charge': {key: value for key, value in requested.items() if value is not None}}
        fresh_preview = _prepare_edit(workshop, arguments, operation['action'])
        check_snapshot(fresh_preview.preview['proposed'], operation['line_preview'])
    charges = [{**row, 'unit_price': parse_money(row['unit_price']) if row['unit_price'] is not None else None} for row in operation['charges']]
    quote = save_draft(workshop.owner, quote.job_id, quote.pk, token=operation['token'], charges=charges,
                       discount=parse_money(operation['discount']), validity_days=quote.validity_days, remarks=quote.remarks, terms=quote.terms)
    return tool_result(operation['action'], 'Quotation draft updated.', data={'quotation': details(quote)})


def _prepare_action(workshop, arguments, action):
    quote = _get(workshop, arguments)
    status = quote.effective_status
    labels = {
        'send_quotation': 'Send the proposed terms for approval',
        'revise_quotation': 'Create a new draft revision',
        'convert_quotation_to_draft': 'Reconcile approved labour and service charges with actual parts',
    }
    if action == 'send_quotation' and (status != Quotation.Status.DRAFT or not quote.lines.exists()):
        raise ToolError('invalid_input', 'Only a quotation draft with at least one line can be sent.')
    if action == 'revise_quotation' and status in (Quotation.Status.DRAFT, Quotation.Status.SUPERSEDED):
        raise ToolError('invalid_input', 'Choose the latest issued quotation to revise.')
    if action == 'convert_quotation_to_draft' and status != Quotation.Status.APPROVED:
        raise ToolError('invalid_input', 'The quotation must be approved before invoice reconciliation.')
    invoice = getattr(quote.job, 'invoice', None)
    if invoice and invoice.is_issued:
        raise ToolError('invalid_input', 'The invoice is already issued.')
    return PreparedWrite(
        {'pk': quote.pk, 'token': preview_quote(quote)['revision_token'], 'action': action,
         'invoice_token': invoice_preview(invoice)['revision'] if invoice else '',
         'recipient_id': quote.job.customer.account_id},
        {'quotation': details(quote), 'action': labels[action], 'destination': (
            'Customer portal' if quote.job.customer.account_id else 'Walk-in review with a manual decision'
         )},
    )


def prepare_send(workshop, arguments):
    return _prepare_action(workshop, arguments, 'send_quotation')


def prepare_revision(workshop, arguments):
    return _prepare_action(workshop, arguments, 'revise_quotation')


def prepare_convert(workshop, arguments):
    return _prepare_action(workshop, arguments, 'convert_quotation_to_draft')


def apply_action(workshop, operation):
    from job_cards.operations import lock_owned_job
    quote = _get(workshop, {'quotation_id': operation['pk']})
    job = lock_owned_job(workshop.owner, quote.job_id)
    name = operation['action']
    check_snapshot(job.customer.account_id, operation['recipient_id'])
    if name == 'send_quotation':
        quote = send_quote(workshop.owner, job.pk, quote.pk, token=operation['token'])
        return tool_result(name, 'Quotation issued for review.', data={'quotation': details(quote)})
    if name == 'revise_quotation':
        quote, _ = create_quote(workshop.owner, job.pk, previous_id=quote.pk, token=operation['token'])
        return tool_result(name, 'Revised quotation draft is ready.', data={'quotation': details(quote)})
    invoice, _ = convert_quote(workshop.owner, job.pk, quote.pk, token=operation['token'], invoice_token=operation['invoice_token'])
    return tool_result(name, 'Invoice draft ready for review.', data={'invoice': invoice_details(invoice), 'quotation': details(quote)})


TOOLS = {
    'search_quotations': spec(search, 'Find quotations by customer, vehicle, reference, date or status. Sent means awaiting approval.', FILTERS),
    'count_quotations': spec(count, 'Count scoped quotations. Use sent for pending approvals.', FILTERS),
    'get_quotation_details': spec(get, 'Show an authorized quotation, charges, validity and status.', SELECTOR),
    'create_quotation_draft': spec(prepare_create, 'Propose creating a quotation draft for a Job Card.', JOB_SELECTOR, apply=apply_create),
    'add_quotation_line': spec(prepare_add, 'Propose one labour, service or inventory part estimate. A part uses item_id and may default to the customer billing price.',
                               {**SELECTOR, 'charge': object_schema(LINE, required=('kind',))}, ('charge',), apply=apply_edit),
    'set_quotation_discount': spec(prepare_discount, 'Propose a BDT discount on a quotation draft.',
                                   {**SELECTOR, 'discount': MONEY}, ('discount',), apply=apply_edit),
    'send_quotation': spec(prepare_send, 'Propose sending an editable quotation for customer review.', SELECTOR, apply=apply_action),
    'revise_quotation': spec(prepare_revision, 'Propose a new draft revision for a previously sent quotation.', SELECTOR, apply=apply_action),
    'convert_quotation_to_draft': spec(prepare_convert, 'Propose reconciling an approved quotation with an invoice draft.', SELECTOR, apply=apply_action),
}
