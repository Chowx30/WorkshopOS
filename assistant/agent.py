"""Run one English text turn for a trusted Django user and server-side session."""

import json
import re

from django.conf import settings
from django.db import DatabaseError
from google.genai import types

from .gemini_client import GeminiError, gemini_connection, generate_content, response_text
from .gemini_tools import declarations, provider_result
from .prompts import SYSTEM_INSTRUCTIONS
from .references import KINDS, contextual_record, prune_references, reference_instructions, remember_results, restore_references
from .results import ToolError, tool_result
from .routing import PAYMENT_REFERENCE, PRONOUN, local_command, selected_tools
from .tools import LEGACY_TOOLS, TOOLS, cancel_tool, confirm_tool, execute_tool, owned_workshop


SESSION_KEY = 'workshopos_assistant'
MAX_HISTORY_TURNS = 6
MAX_HISTORY_BYTES = 64 * 1024
MAX_COMMAND_CHARS = 2_000
TOOL_NAME = re.compile(r'[a-zA-Z_][a-zA-Z0-9_.:-]{0,63}')
LOOKUP_FIELDS = {
    'query', 'reference', 'part_number', 'part_name', 'category', 'brand', 'storage_location',
    'customer_query', 'customer_name', 'vehicle_query', 'registration_number', 'make', 'model', 'item_query', 'technician_query',
}
TURN_LIMIT_MESSAGE = 'Ask AI reached its per-turn processing limit. Try a more specific request.'


def workshop_ai_enabled(workshop_id):
    allowed = [part.strip() for part in settings.GEMINI_ALLOWED_WORKSHOP_IDS.split(',') if part.strip()]
    return str(workshop_id) in allowed and all(re.fullmatch(r'[1-9][0-9]{0,18}', value) for value in allowed)


def authorized_workshop(user):
    workshop = owned_workshop(user)
    if not workshop_ai_enabled(workshop.pk):
        raise ToolError('ai_not_enabled', 'Gemini is only enabled for explicitly permitted demonstration workshops.')
    return workshop


def _state_for(user, session):
    try:
        workshop = authorized_workshop(user)
    except ToolError:
        session.pop(SESSION_KEY, None)
        raise
    scope = [user.pk, workshop.pk]
    state = session.get(SESSION_KEY)
    if not state or state['scope'] != scope:
        state = {'scope': scope, 'history': [], 'pending': None, 'references': {}}
        session[SESSION_KEY] = state
    elif 'references' not in state:
        state['references'] = restore_references(state['history'])
        session[SESSION_KEY] = state
    return state


def _limit(value, default, maximum):
    try:
        value = int(value)
    except (ValueError, TypeError):
        return default
    return min(value, maximum) if value > 0 else default


def _content(role, text):
    return types.Content(role=role, parts=[types.Part(text=text)])


def _serialize(contents):
    # The SDK round-trips binary thought signatures using base64 in JSON mode.
    return [content.model_dump(mode='json', exclude_none=True) for content in contents]


def _history_size(history):
    return len(json.dumps(history, separators=(',', ':')))


def _add_history(state, turn):
    history = (state['history'] + [turn])[-MAX_HISTORY_TURNS:]
    while history and _history_size(history) > MAX_HISTORY_BYTES:
        history.pop(0)
    state['history'] = history


def _reply(code, message, *, results=(), preview=None):
    return {'code': code, 'message': message, 'tool_results': list(results), 'preview': preview}


def _local_result(result):
    return {key: value for key, value in result.items() if key != 'confirmation'}


def _pending_reply(pending, results=()):
    return _reply('confirmation_required', 'Review this proposal and confirm before saving.',
                  results=results, preview=pending['preview'])


def _arguments_key(action, arguments):
    tool = TOOLS.get(action)
    fields = (tool.parameters or {}).get('properties', {}) if tool else {}
    normalized = {
        key: value.strip().lower()
        if action.startswith(('search_', 'get_')) and key in LOOKUP_FIELDS and isinstance(value, str)
        and len(value) <= fields.get(key, {}).get('maxLength', 255) else value
        for key, value in arguments.items()
    }
    return action, json.dumps(normalized, sort_keys=True, separators=(',', ':'))


def _execute(user, workshop_id, action, arguments, target, *, references, command, declared):
    if action not in declared:
        return tool_result('unknown_tool', 'That tool is unavailable.', code='unknown_tool')
    if target and TOOLS[action].apply is not None and action != target.action:
        return tool_result(action, 'This request refers to an inventory stock adjustment.', code='context_mismatch')
    if target and action == target.action:
        query = arguments.get('query')
        selector = arguments.get('item_id', target.record_id)
        if (
            type(selector) is not int or selector != target.record_id or 'part_number' in arguments
            or ('query' in arguments and (
                not isinstance(query, str) or query.strip().lower() not in {'it', 'that item', 'that inventory item'}
            ))
            or arguments.get('direction', target.direction) != target.direction
        ):
            return tool_result(action, 'Use the inventory item and change direction from the conversation.',
                               code='context_mismatch')
        arguments = {**arguments, **target.arguments, 'direction': target.direction}
        arguments.pop('query', None)
    if action == 'convert_booking':
        # Only structured local user selection can supply conversion choices.
        arguments = {key: value for key, value in arguments.items()
                     if key not in {'customer_choice', 'vehicle_choice', 'separate_records'}}
    if action not in LEGACY_TOOLS and PRONOUN.search(command):
        focus = references.get('focus')
        if focus:
            selector = KINDS[focus].selector
            fields = TOOLS[action].parameters['properties']
            recent = references.get(focus, {}).get('recent')
            if recent and selector in fields and 'query' not in arguments and 'reference' not in arguments:
                if selector in arguments and arguments[selector] != recent['id'] and re.search(
                    r'\b(?:this|that|same|previous)\s+' + re.escape(KINDS[focus].label) + r'\b', command, re.I,
                ):
                    return tool_result(action, 'The request refers to a different record than the current selection.', code='context_mismatch')
                if selector not in arguments:
                    arguments = {**arguments, selector: recent['id']}
    return execute_tool(user, action, arguments, workshop_id=workshop_id)


def _ambiguity(results, *, include_search=False):
    return next((result for result in reversed(results)
                 if result['code'] in {'ambiguous', 'possible_duplicate'}
                 or (include_search and result['ambiguous_matches'] and result['action'].startswith('search_'))), None)


def _tool_summary(results, *, limit_code=None):
    if ambiguous := _ambiguity(results, include_search=True):
        return 'ambiguous', ambiguous['message']
    for result in reversed(results):
        if result['code'] == 'not_found' or result['data'].get('matches') == []:
            return 'not_found', result['message']
        if result['success']:
            if not limit_code:
                return 'ok', result['message']
            break
    if limit_code:
        return limit_code, TURN_LIMIT_MESSAGE
    if results and results[-1]['action'] not in LEGACY_TOOLS and results[-1]['code'] in {
        'missing_fields', 'invalid_input', 'no_changes', 'context_mismatch', 'context_required',
    }:
        result = results[-1]
        details = result['field_errors']
        message = result['message']
        if details:
            message += ' ' + ' '.join(f'{field.replace("_", " ")}: {errors[0]}' for field, errors in details.items() if errors)
        return result['code'], message
    return 'tool_loop', 'Ask AI stopped repeating the same lookup. Try a name, number, or record reference.'


def _finish_turn(session, state, turn, code, message, results):
    remember_results(state['references'], results)
    _add_history(state, _serialize(turn + [_content('model', message)]))
    session[SESSION_KEY] = state
    return _reply(code, message, results=results)


def run_turn(user, session, command, *, request_gate=None):
    """Start a turn. Only trusted transport code may supply the user and server-side session."""
    results = []
    try:
        state = _state_for(user, session)
        if state['pending']:
            return _pending_reply(state['pending'])
        if not isinstance(command, str) or not command.strip() or len(command) > MAX_COMMAND_CHARS:
            raise ToolError('invalid_command', f'Enter a command of up to {MAX_COMMAND_CHARS} characters.')
        try:
            command.encode('utf-8')
        except UnicodeEncodeError:
            raise ToolError('invalid_command', 'Enter a command using valid text.') from None
        secrets = (settings.GEMINI_API_KEY, settings.SECRET_KEY, settings.DATABASES['default'].get('PASSWORD'))
        if any(secret and secret in command for secret in secrets) or re.search(
            r'(?i)\b(?:postgres(?:ql)?|mysql)://|\bAIza[A-Za-z0-9_-]{30,}|\b(?:password|api[_ -]?key|secret[_ -]?key)\s*[:=]\s*\S+', command,
        ):
            raise ToolError('invalid_command', 'Remove credentials from your command.')

        try:
            before_pruning = contextual_record(command, state['references'])
        except ToolError:
            before_pruning = None
        prune_references(state['references'], state['scope'][1])
        session[SESSION_KEY] = state
        if before_pruning and not any(
            row and row['id'] == before_pruning.record_id
            for row in state['references'].get(before_pruning.entity, {}).values()
        ):
            message = 'That record is no longer available in this workshop.'
            return _reply('not_found', message, results=[_local_result(tool_result(before_pruning.action, message, code='not_found'))])
        if local := local_command(command, state['references']):
            if request_gate:
                request_gate()
            action, arguments, private_reference = local
            result = execute_tool(user, action, arguments, workshop_id=state['scope'][1], private_payment_reference=private_reference)
            if result['confirmation_required']:
                pending = {'action': action, 'preview': result['data']['preview'], 'grant': result['confirmation'], 'turn': []}
                state['pending'] = pending
                session[SESSION_KEY] = state
                return _pending_reply(pending)
            return _finish_turn(session, state, [_content('user', f'Handled locally: {action}.')],
                                result['code'], result['message'], [_local_result(result)])
        if PAYMENT_REFERENCE.search(command):
            return _reply('private_reference', 'To keep the reference local, enter “Record 200 cash for invoice INV-000001 reference ABC123” or use the invoice payment form.')

        turn = [_content('user', command.strip())]
        try:
            target = contextual_record(command, state['references'])
        except ToolError as error:
            return _finish_turn(session, state, turn, error.code, str(error), [])
        if target and target.direction is None:
            if request_gate:
                request_gate()
            result = execute_tool(user, target.action, target.arguments, workshop_id=state['scope'][1])
            if target.phone_requested and result['success']:
                result['message'] = 'The customer’s phone number is on screen.'
            return _finish_turn(session, state, turn, result['code'], result['message'], [_local_result(result)])

        history = [types.Content.model_validate(content) for turn in state['history'] for content in turn]
        names = selected_tools(command, state['references'].get('focus'), target)
        declared = set(names)
        config = types.GenerateContentConfig(
            system_instruction=SYSTEM_INSTRUCTIONS + reference_instructions(state['references'], target),
            tools=[types.Tool(function_declarations=list(declarations(names)))],
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            max_output_tokens=1024,
        )
        request_limit = _limit(settings.GEMINI_MAX_API_REQUESTS, default=4, maximum=6)
        calls_left = _limit(settings.GEMINI_MAX_TOOL_CALLS, default=6, maximum=12)
        executed = {}

        with gemini_connection() as client:
            for request_index in range(request_limit):
                if request_gate:
                    request_gate(provider_request=True)
                stage = 'function response' if request_index else 'initial generation'
                content = generate_content(client, history + turn, config, stage=stage)
                if request_gate:
                    request_gate()
                calls = [part.function_call for part in content.parts if part.function_call is not None]
                if ambiguous := _ambiguity(results, include_search=bool(calls)):
                    return _finish_turn(session, state, turn, 'ambiguous', ambiguous['message'], results)
                if not calls:
                    if results and any(row['action'] not in LEGACY_TOOLS for row in results):
                        code, message = _tool_summary(results)
                        return _finish_turn(session, state, turn, code, message, results)
                    if len(names) < len(TOOLS) and not results and re.match(
                        r'\s*(?:please\s+)?(?:accept|reject|cancel|convert|assign|reassign|issue|return|publish|record|register|create|add|update|change)\b', command, re.I,
                    ):
                        return _finish_turn(session, state, turn, 'context_required',
                                            'Name the record and the change you want to review.', results)
                    message = response_text(content)
                    remember_results(state['references'], results)
                    _add_history(state, _serialize(turn + [content]))
                    session[SESSION_KEY] = state
                    return _reply('ok', message, results=results)
                if any(not call.name or not TOOL_NAME.fullmatch(call.name) for call in calls):
                    raise GeminiError('invalid_function_call')
                keys = [_arguments_key(call.name, call.args or {}) for call in calls]
                if all(key in executed for key in keys):
                    code, message = _tool_summary([executed[key] for key in keys])
                    return _finish_turn(session, state, turn, code, message, results)
                if len(calls) > calls_left:
                    return _finish_turn(session, state, turn, 'tool_limit', TURN_LIMIT_MESSAGE, results)
                calls_left -= len(calls)
                if sum(TOOLS[call.name].apply is not None for call in calls if call.name in TOOLS) > 1:
                    raise ToolError('multiple_writes', 'Request one change at a time so each preview can be approved.')

                pending = None
                indexed_calls = list(enumerate(zip(calls, keys)))
                # Resolve lookups before considering a write in the same batch.
                indexed_calls.sort(key=lambda entry: entry[1][0].name in TOOLS and TOOLS[entry[1][0].name].apply is not None)
                responses = {}
                for index, (call, key) in indexed_calls:
                    if key not in executed:
                        blocking_lookup = _ambiguity(results, include_search=True) if call.name in TOOLS and TOOLS[call.name].apply else None
                        result = tool_result(call.name, 'Choose a record before requesting the change.', code='context_required') if blocking_lookup else _execute(
                            user, state['scope'][1], call.name, call.args or {}, target,
                            references=state['references'], command=command, declared=declared,
                        )
                        executed[key] = result
                        if not result['confirmation_required']:
                            results.append(_local_result(result))
                    result = executed[key]
                    responses[index] = types.Part(function_response=types.FunctionResponse(
                        name=call.name, id=call.id, response=provider_result(result),
                    ))
                    if result['confirmation_required']:
                        pending = {
                            'action': result['action'], 'preview': result['data']['preview'],
                            'grant': result['confirmation'], 'index': index,
                        }
                turn.extend((content, types.Content(role='user', parts=[responses[i] for i in range(len(calls))])))
                if pending:
                    saved_turn = _serialize(turn) if pending['action'] in LEGACY_TOOLS else []
                    pending['turn'] = saved_turn if _history_size(saved_turn) <= MAX_HISTORY_BYTES else []
                    state['pending'] = pending
                    remember_results(state['references'], results)
                    session[SESSION_KEY] = state
                    return _pending_reply(pending, results)
                local_result = results[-1] if results else None
                if local_result and local_result['code'] in {'selection_required', 'billing_price_required'}:
                    return _finish_turn(session, state, turn, local_result['code'], local_result['message'], results)
                if local_result and local_result['success'] and local_result['action'] in {
                    'get_workshop_summary', 'get_collections', 'get_invoice_details', 'get_job_invoice', 'get_invoice_payments',
                    'get_payment_details', 'get_job_parts', 'get_repair_timeline', 'get_job_technician', 'count_bookings',
                    'get_quotation_details', 'get_operational_report', 'get_business_preferences',
                    'get_notification_details', 'list_unread_notifications', 'count_unread_notifications', 'compare_monthly_collections',
                } and len(calls) == 1 and not re.search(r'\b(?:and|then)\b', command, re.I):
                    return _finish_turn(session, state, turn, 'ok', local_result['message'], results)
            code, message = _tool_summary(results, limit_code='request_limit')
            return _finish_turn(session, state, turn, code, message, results)
    except (ToolError, GeminiError) as error:
        if results:
            remember_results(state['references'], results)
            session[SESSION_KEY] = state
        return _reply(error.code, str(error), results=results)
    except DatabaseError:
        return _reply('database_error', 'Could not verify workshop access. Try again later.')


def resolve_pending(user, session, *, approved):
    """Resolve a preview only after a separate explicit action from the trusted UI."""
    try:
        state = _state_for(user, session)
        pending = state['pending']
        if pending is None:
            return _reply('no_pending_action', 'There is no proposed change to review.')
        if type(approved) is not bool:
            return _pending_reply(pending)
        grant = pending['grant']
        if approved:
            result = confirm_tool(user, grant['id'], grant['operation'], approved=True)
        else:
            result = cancel_tool(user, grant['id'], grant['operation'])
        if result['code'] in ('database_error', 'transaction_required'):
            return _reply(result['code'], result['message'], preview=pending['preview'])

        if result['success']:
            remember_results(state['references'], [result])
        turn = pending['turn']
        if turn:
            turn[-1]['parts'][pending['index']]['function_response']['response'] = provider_result(result)
            outcome = 'WorkshopOS resolved the preview. Outcome ' + result['code'] + '.'
            turn.extend(_serialize([_content('model', outcome)]))
            _add_history(state, turn)
        elif pending['action'] not in LEGACY_TOOLS:
            _add_history(state, _serialize([
                _content('user', f'WorkshopOS reviewed the {pending["action"]} proposal.'),
                _content('model', f'WorkshopOS reported outcome {result["code"]}.'),
            ]))
        state['pending'] = None
        session[SESSION_KEY] = state
        return _reply(result['code'], result['message'], results=[_local_result(result)])
    except ToolError as error:
        return _reply(error.code, str(error))
    except DatabaseError:
        return _reply('database_error', 'Could not verify workshop access. Try again later.')
