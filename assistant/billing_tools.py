import re
from uuid import uuid4

from django.db.models import F

from billing.models import Invoice, InvoiceLine, Payment, ZERO
from billing.queries import filter_invoices, with_payment_total, workshop_invoices
from billing.services import create_invoice, invoice_preview, issue_invoice, preview_draft_changes, record_payment, save_invoice_draft
from job_cards.operations import lock_owned_job

from .input_schema import QUERY, RECORD_ID, object_schema
from .job_tool_inputs import JOB_SELECTOR
from .job_tools import _job_option, _jobs, _select_job
from .operation_helpers import MONEY, check_snapshot, enum, integer, listed, local_stamp, money, parse_money, pick, selectors, spec
from .results import PreparedWrite, ToolError, tool_result


SELECTOR = selectors('invoice_id')
STATUSES = ('draft', *Invoice.PaymentStatus.values, 'outstanding')
METHOD = enum(Payment.Method.values)
CHARGE = {
    'kind': enum((InvoiceLine.Kind.LABOUR, InvoiceLine.Kind.SERVICE)),
    'description': QUERY, 'quantity': integer(1, 2_147_483_647), 'unit_price': MONEY,
}


def _rows(workshop):
    return workshop_invoices(workshop).select_related('job__customer', 'job__vehicle', 'job__workshop')


def invoice_record(invoice):
    job = invoice.job
    return {'id': invoice.pk, 'reference': invoice.reference, 'job_reference': job.reference,
            'status_label': invoice.payment_label if invoice.is_issued else 'Draft',
            'customer_name': invoice.customer_details.get('full_name', job.customer.full_name),
            'registration_number': invoice.vehicle_details.get('registration_number', job.vehicle.registration_number),
            'total': money(invoice.grand_total) if invoice.is_issued else None,
            'collected': money(invoice.amount_paid) if invoice.is_issued else None,
            'outstanding': money(invoice.outstanding) if invoice.is_issued else None,
            'issued_at': local_stamp(invoice.issued_at), 'currency': 'BDT'}


def _search(rows, query):
    if match := re.fullmatch(r'INV-([0-9]{1,19})', query.upper()):
        number = int(match[1])
        return rows.filter(pk=number) if 0 < number < 2**63 else rows.none()
    return filter_invoices(rows, {'q': query})


def _pick(workshop, arguments):
    return pick(_rows(workshop).prefetch_related('payments'), arguments, 'invoice_id', 'invoice', invoice_record, search=_search)


def search_invoices(workshop, arguments):
    rows = with_payment_total(_rows(workshop))
    if query := arguments.get('query', '').strip():
        rows = _search(rows, query)
    status = arguments.get('status')
    if status == 'outstanding':
        rows = rows.filter(issued_at__isnull=False, grand_total__gt=F('paid_total'))
    elif status:
        rows = filter_invoices(rows, {'status': status})
    return listed('search_invoices', rows.order_by('-created_at', '-pk'), invoice_record, 'invoices', ambiguous=True)


def _lines(lines):
    return [{'description': row.description, 'charge_type': row.get_kind_display(), 'quantity': row.quantity,
             'unit_price': money(row.unit_price), 'line_total': money(row.total), 'part_number': row.part_number,
             'line_id': row.pk if row.kind != InvoiceLine.Kind.PART else None} for row in lines]


def invoice_details(invoice, preview=None):
    preview = preview if preview is not None else invoice_preview(invoice)
    return {**invoice_record(invoice), 'total': money(preview['total']), 'subtotal': money(preview['subtotal']),
            'discount': money(invoice.discount), 'booking_reference': preview['booking_reference'],
            'vehicle': {'registration_number': preview['vehicle_details']['registration_number'],
                        'make': preview['vehicle_details']['make'], 'model': preview['vehicle_details']['model']},
            'lines': _lines(preview['lines'])}


def get_invoice_details(workshop, arguments):
    invoice = _pick(workshop, arguments)
    return tool_result('get_invoice_details', 'The invoice breakdown is on screen.', data={'invoice': invoice_details(invoice)})


def get_job_invoice(workshop, arguments):
    job = _select_job(_jobs(workshop), arguments)
    invoice = _rows(workshop).prefetch_related('payments').filter(job=job).first()
    if invoice is None:
        return tool_result('get_job_invoice', 'There is no invoice for this Job Card yet.', code='not_found', data={'job_card': _job_option(job)})
    return tool_result('get_job_invoice', 'The invoice breakdown is on screen.', data={'invoice': invoice_details(invoice)})


def prepare_create(workshop, arguments):
    job = _select_job(_jobs(workshop), arguments)
    if _rows(workshop).filter(job=job).exists():
        raise ToolError('no_changes', 'This Job Card already has an invoice. Open it to review the charges.')
    return PreparedWrite({'job_card': _job_option(job)}, {'job_card': _job_option(job), 'action': 'Create invoice draft',
                         'billing_rule': 'Booking estimates need owner review before being added as a charge.'})


def apply_create(workshop, operation):
    job = lock_owned_job(workshop.owner, operation['job_card']['id'])
    check_snapshot(_job_option(job), operation['job_card'])
    invoice, created = create_invoice(workshop.owner, job.pk)
    if not created:
        raise ToolError('stale_confirmation', 'An invoice has already been created for this job.')
    return tool_result('create_invoice_draft', 'Invoice draft created.', data={'invoice': invoice_details(invoice)})


def _draft(workshop, arguments):
    if 'job_id' in arguments:
        if 'invoice_id' in arguments or 'query' in arguments:
            raise ToolError('invalid_input', 'Use one invoice or Job Card selector.')
        invoice = _rows(workshop).filter(job_id=arguments['job_id']).first()
        if invoice is None:
            raise ToolError('not_found', 'Create a draft invoice for this job first.')
    else:
        invoice = _pick(workshop, arguments)
    if invoice.is_issued:
        raise ToolError('invalid_input', 'Issued invoices cannot be edited.')
    return invoice


def _charge_values(row):
    return {'kind': row.kind, 'description': row.description, 'quantity': row.quantity, 'unit_price': money(row.unit_price)}


def _edit(workshop, arguments, action):
    invoice = _draft(workshop, arguments)
    preview = invoice_preview(invoice)
    previous = [line for line in preview['lines'] if line.kind != InvoiceLine.Kind.PART]
    charges = [_charge_values(line) for line in previous]
    discount = invoice.discount
    if action == 'add_invoice_charge':
        charges.append({**arguments['charge'], 'quantity': arguments['charge'].get('quantity', 1)})
    elif action == 'correct_invoice_charge':
        index = next((index for index, line in enumerate(previous) if line.pk == arguments['line_id']), None)
        if index is None:
            raise ToolError('not_found', 'Select a labour or service line from the current draft.')
        if arguments.get('remove'):
            if 'changes' in arguments:
                raise ToolError('invalid_input', 'Choose one correction or remove the charge.')
            charges.pop(index)
        elif arguments.get('changes'):
            charges[index].update(arguments['changes'])
        else:
            raise ToolError('missing_fields', 'Provide the charge correction or choose removal.', missing_fields=['changes'])
    else:
        discount = parse_money(arguments['discount'])
    old_details = invoice_details(invoice, preview)
    normalized, parts = preview_draft_changes(invoice, [{**row, 'unit_price': parse_money(row['unit_price'])} for row in charges], discount)
    return PreparedWrite(
        {'id': invoice.pk, 'revision': preview['revision'], 'discount': money(discount),
         'charges': [_charge_values(line) for line in normalized], 'action': action},
        {'invoice': old_details, 'proposed': {'subtotal': money(invoice.subtotal), 'discount': money(discount),
                                             'total': money(invoice.grand_total), 'lines': _lines(normalized + parts)}},
    )


def prepare_add(workshop, arguments):
    return _edit(workshop, arguments, 'add_invoice_charge')


def prepare_correct(workshop, arguments):
    return _edit(workshop, arguments, 'correct_invoice_charge')


def prepare_discount(workshop, arguments):
    return _edit(workshop, arguments, 'set_invoice_discount')


def _locked_draft(workshop, operation):
    invoice = _pick(workshop, {'invoice_id': operation['id']})
    job = lock_owned_job(workshop.owner, invoice.job_id)
    invoice = job.invoice
    if invoice.is_issued:
        raise ToolError('stale_confirmation', 'The invoice was already issued.')
    check_snapshot(invoice_preview(invoice)['revision'], operation['revision'])
    return invoice


def apply_edit(workshop, operation):
    invoice = _locked_draft(workshop, operation)
    revised = save_invoice_draft(workshop.owner, invoice.job_id,
                                 charges=[{**row, 'unit_price': parse_money(row['unit_price'])} for row in operation['charges']],
                                 discount=parse_money(operation['discount']), revision=operation['revision'])
    return tool_result(operation['action'], 'Invoice draft updated.', data={'invoice': invoice_details(revised)})


def prepare_issue(workshop, arguments):
    invoice = _draft(workshop, arguments)
    preview = invoice_preview(invoice)
    if not preview['can_issue']:
        raise ToolError('invalid_input', 'Add a valid charge or part and review the discount before issuing.')
    from quotations.services import require_invoice_approval
    require_invoice_approval(invoice, preview)
    return PreparedWrite({'id': invoice.pk, 'revision': preview['revision']},
                         {'invoice': invoice_details(invoice, preview), 'action': 'Issue and lock the invoice'})


def apply_issue(workshop, operation):
    invoice = _locked_draft(workshop, operation)
    issued, created = issue_invoice(workshop.owner, invoice.job_id, revision=operation['revision'])
    if not created:
        raise ToolError('stale_confirmation', 'The invoice was already issued.')
    return tool_result('issue_invoice', 'Invoice issued.', data={'invoice': invoice_details(issued)})


def payment_record(payment):
    return {'id': payment.pk, 'amount': money(payment.amount), 'payment_method': payment.get_method_display(),
            'received_at': local_stamp(payment.created_at), 'invoice_id': payment.invoice_id,
            'invoice_reference': payment.invoice.reference, 'currency': 'BDT'}


def get_payments(workshop, arguments):
    invoice = _pick(workshop, arguments)
    result = listed('get_invoice_payments', invoice.payments.select_related('invoice'), payment_record, 'recorded payments')
    result['data']['invoice'] = invoice_record(invoice)
    return result


def get_payment(workshop, arguments):
    payment = Payment.objects.filter(invoice__in=_rows(workshop), pk=arguments['payment_id']).select_related('invoice').first()
    if payment is None:
        raise ToolError('not_found', 'No payment matched in your workshop.')
    return tool_result('get_payment_details', 'The recorded payment is on screen.', data={'payment': payment_record(payment)})


def prepare_payment(workshop, arguments):
    invoice = _pick(workshop, arguments)
    if not invoice.is_issued or invoice.outstanding <= ZERO:
        raise ToolError('invalid_input', 'Choose an issued invoice with an outstanding balance.')
    amount = invoice.outstanding if arguments['amount'].strip().casefold() == 'full' else parse_money(arguments['amount'], allow_zero=False)
    if amount > invoice.outstanding:
        raise ToolError('invalid_input', 'The payment exceeds the outstanding balance.')
    reference = arguments.get('transaction_reference', '').strip()
    if reference and invoice.payments.filter(method=arguments['method'], transaction_reference=reference).exists():
        raise ToolError('possible_duplicate', 'That payment reference is already recorded for this invoice and method.')
    snapshot = invoice_record(invoice)
    return PreparedWrite(
        {'id': invoice.pk, 'before': snapshot, 'amount': money(amount), 'method': arguments['method'],
         'transaction_reference': reference, 'token': str(uuid4())},
        {'invoice': snapshot, 'vehicle': invoice.vehicle_details, 'proposed_payment': money(amount),
         'payment_method': Payment.Method(arguments['method']).label, 'remaining_balance': money(invoice.outstanding - amount),
         'action': 'Record money already received', 'currency': 'BDT'},
    )


def apply_payment(workshop, operation):
    invoice = _pick(workshop, {'invoice_id': operation['id']})
    job = lock_owned_job(workshop.owner, invoice.job_id)
    invoice = job.invoice
    check_snapshot(invoice_record(invoice), operation['before'])
    payment, _ = record_payment(workshop.owner, job.pk, amount=parse_money(operation['amount'], allow_zero=False),
                                 method=operation['method'], transaction_reference=operation['transaction_reference'], token=operation['token'])
    return tool_result('record_invoice_payment', 'Payment received was recorded.', data={'payment': payment_record(payment), 'invoice': invoice_record(invoice)})


DRAFT_SELECTOR = {**SELECTOR, 'job_id': RECORD_ID}
TOOLS = {
    'search_invoices': spec(search_invoices, 'List invoices including draft, unpaid, partial, paid or outstanding. Search customer, registration or reference.',
                            {'query': QUERY, 'status': enum(STATUSES)}),
    'get_invoice_details': spec(get_invoice_details, 'Show a draft or issued invoice breakdown and its balance.', SELECTOR),
    'get_job_invoice': spec(get_job_invoice, 'Read an invoice or bill by the associated job selector.', JOB_SELECTOR),
    'create_invoice_draft': spec(prepare_create, 'Prepare the only invoice draft for a job. Issued parts are included; estimated booking price is excluded.',
                                 JOB_SELECTOR, apply=apply_create),
    'add_invoice_charge': spec(prepare_add, 'Add a labour or a service charge to a draft. Quantity defaults to one.',
                                {**DRAFT_SELECTOR, 'charge': object_schema(CHARGE, required=('kind', 'description', 'unit_price'))},
                                ('charge',), apply=apply_edit),
    'correct_invoice_charge': spec(prepare_correct, 'Correct a particular labour or service line by displayed line ID, or remove it.',
                                    {**DRAFT_SELECTOR, 'line_id': RECORD_ID, 'changes': object_schema(CHARGE, minProperties=1), 'remove': {'type': 'boolean'}},
                                    ('line_id',), apply=apply_edit),
    'set_invoice_discount': spec(prepare_discount, 'Set the BDT discount on the draft invoice.',
                                  {**DRAFT_SELECTOR, 'discount': MONEY}, ('discount',), apply=apply_edit),
    'issue_invoice': spec(prepare_issue, 'Prepare final issue of a reviewed invoice. An issued invoice and its parts will be locked.',
                          DRAFT_SELECTOR, apply=apply_issue),
    'get_invoice_payments': spec(get_payments, 'Read payment history and remaining balance for one invoice.', SELECTOR),
    'get_payment_details': spec(get_payment, 'Read one recorded payment by its trusted ID.', {'payment_id': RECORD_ID}, ('payment_id',)),
    'record_invoice_payment': spec(prepare_payment, 'Record money already received. Use a BDT decimal string or full to settle the outstanding balance. Never transfer money.',
                                    {**SELECTOR, 'amount': {**MONEY, 'description': 'A BDT decimal string or full.'}, 'method': METHOD},
                                    ('amount', 'method'), apply=apply_payment),
}
