"""Display scoped tool results locally without returning provider or approval metadata."""

from django.urls import reverse

from .references import ACTION_KINDS


RECORD_FIELDS = (
    'full_name', 'phone', 'email', 'reference', 'status_label', 'registration_number', 'make', 'model',
    'part_name', 'part_number', 'quantity', 'reorder_level', 'stock_status', 'unit_price', 'currency',
    'estimated_completion', 'complaint', 'diagnosis', 'work_description', 'customer_name',
    'service_name', 'appointment', 'duration_minutes', 'pricing_type', 'estimated_price', 'rejection_reason',
    'cancellation_reason', 'job_reference', 'booking_reference', 'specialization', 'active_jobs', 'experience_years',
    'active', 'issued_at', 'subtotal', 'discount', 'total', 'outstanding', 'collected', 'lines', 'payment_method',
    'amount', 'received_at', 'invoice_reference', 'event', 'event_at', 'customer_visible', 'update', 'issued_before',
    'issued_after', 'stock_after', 'billing_unit_price', 'line_total', 'choice', 'customer_choice',
    'revision', 'expires_at', 'remarks', 'terms', 'validity_days', 'category', 'read',
)
RECORD_OBJECTS = ('customer', 'vehicle', 'job_card', 'item', 'booking', 'technician', 'invoice', 'payment', 'quotation', 'notification')
DETAIL_ROUTES = {
    'customer': 'customers:detail', 'vehicle': 'vehicles:detail', 'job_card': 'job_cards:detail',
    'item': 'inventory:edit', 'booking': 'workshops:booking_detail', 'technician': 'workshops:technician_detail',
    'invoice': 'billing:detail', 'quotation': 'quotations:detail', 'notification': 'notifications:open',
}


def _record(data, *, entity=None, include_id=False):
    row = {key: data[key] for key in RECORD_FIELDS if data.get(key) not in ('', None)}
    if entity == 'job_card' and data.get('notes'):
        row['internal_notes'] = data['notes']
    if include_id and 'id' in data:
        row['id'] = data['id']
    if type(data.get('id')) is int and entity in DETAIL_ROUTES:
        row['detail_url'] = reverse(DETAIL_ROUTES[entity], args=[data['id']])
    if entity == 'payment' and type(data.get('invoice_id')) is int:
        row['detail_url'] = reverse(DETAIL_ROUTES['invoice'], args=[data['invoice_id']])
    for key in RECORD_OBJECTS:
        if key in data and isinstance(data[key], dict):
            nested = _record(data[key])
            if nested:
                row[key] = nested
    return row


def _inventory_count(counts):
    return (
        f"Inventory has {counts['total_items']} distinct items and {counts['total_units']} total units. "
        f"The breakdown is {counts['in_stock']} in stock, {counts['low_stock']} low on stock, "
        f"and {counts['out_of_stock']} out of stock."
    )


def assistant_message(reply):
    message = {'role': 'assistant', 'text': reply['message'], 'sections': []}
    results = reply['tool_results']
    successful = [
        result for result in results
        if result['success'] and result['data'].get('matches') != []
    ]
    matches = next((result for result in reversed(results) if result['ambiguous_matches']), None)
    if matches and not matches['success'] and reply['code'] == 'ambiguous':
        successful.append(matches)
    for result in results:
        if result['code'] in {'selection_required', 'billing_price_required'} and result not in successful:
            successful.append(result)
    for result in successful:
        data = result['data']
        rows = []
        label = result['message']
        if result['success'] and result['action'] == 'count_inventory':
            label = _inventory_count(data['counts'])
            if reply['code'] == 'ok':
                message['text'] = label
                continue
        elif 'count' in data or 'counts' in data:
            rows = [data.get('counts', {'count': data.get('count')})]
        else:
            rows = [_record(data[key], entity=key) for key in RECORD_OBJECTS if key in data]
            if 'summary' in data:
                rows.append(data['summary'])
            if 'parts_total' in data:
                rows.append({'parts_total': data['parts_total'], 'currency': 'BDT'})
            matches = result['ambiguous_matches'] or data.get('matches', [])
            entity = ACTION_KINDS.get(result['action'])
            if result['action'] in {'get_job_parts', 'get_repair_timeline'}:
                entity = None
            if result['action'] == 'list_technician_jobs':
                entity = 'job_card'
            rows.extend(_record(record, entity=entity, include_id=bool(result['ambiguous_matches'])) for record in matches)
            for key in ('workloads', 'payment_methods', 'customer_choices', 'vehicle_choices'):
                if key in data and data[key]:
                    rows.append({key: data[key]})
            rows = [row for row in rows if row]
        for table in data.get('report_tables', ()):
            message['sections'].append({'label': table['title'], 'rows': table['rows'], 'has_more': table['has_more']})
        if rows or label != message['text']:
            message['sections'].append({
                'label': label if label != message['text'] else '', 'rows': rows, 'has_more': data.get('has_more', False),
            })
    return message


def spoken_message(reply, message):
    results = [item for item in reply['tool_results'] if item['success'] and item['data'].get('matches') != []]
    if reply['code'] != 'ok' or any(item['action'] == 'count_inventory' for item in results):
        return message['text']
    if any('summary' in item['data'] for item in results):
        return message['text']
    if len(results) == 1:
        result = results[0]
        action = result['action']
        if action in {'search_inventory', 'get_low_stock_items', 'get_out_of_stock_items', 'search_job_cards'}:
            count = len(result['data']['matches'])
            if count:
                amount = f'{count} or more matches' if result['data'].get('has_more') else (
                    'one match' if count == 1 else f'{count} matches'
                )
                return f'I found {amount}. The details are on screen.'
            return 'I did not find any matching records.'
        if action in {'get_inventory_item', 'get_job_card_details', 'get_invoice_details', 'get_job_invoice',
                      'get_invoice_payments', 'get_payment_details', 'get_job_parts', 'get_repair_timeline'}:
            return 'I found the record. The details are on screen.'
    return message['text']


def committed_data(result):
    # The panel already has the authorized preview. Keep stored notes out of the response.
    data = result['data']
    return {
        name: {key: value for key, value in record.items() if key != 'notes'}
        if name in RECORD_OBJECTS else record
        for name, record in data.items()
    }
