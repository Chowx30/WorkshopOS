"""Display scoped tool results locally without returning provider or approval metadata."""


RECORD_FIELDS = (
    'full_name', 'phone', 'email', 'reference', 'status_label', 'registration_number', 'make', 'model',
    'part_name', 'part_number', 'quantity', 'reorder_level', 'stock_status', 'unit_price', 'currency',
    'estimated_completion', 'complaint', 'diagnosis', 'work_description',
)
RECORD_OBJECTS = ('customer', 'vehicle', 'job_card', 'item')


def _record(data, *, include_id=False):
    row = {key: data[key] for key in RECORD_FIELDS if data.get(key) not in ('', None)}
    if include_id and 'id' in data:
        row['id'] = data['id']
    for key in RECORD_OBJECTS:
        if key in data:
            row[key] = _record(data[key])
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
            rows = [_record(data[key]) for key in RECORD_OBJECTS if key in data]
            matches = result['ambiguous_matches'] or data.get('matches', [])
            rows.extend(_record(record, include_id=bool(result['ambiguous_matches'])) for record in matches)
        if rows or label != message['text']:
            message['sections'].append({
                'label': label if label != message['text'] else '', 'rows': rows, 'has_more': data.get('has_more', False),
            })
    return message


def spoken_message(reply, message):
    results = [item for item in reply['tool_results'] if item['success'] and item['data'].get('matches') != []]
    if reply['code'] != 'ok' or any(item['action'] == 'count_inventory' for item in results):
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
        if action in {'get_inventory_item', 'get_job_card_details'}:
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
