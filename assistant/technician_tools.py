from uuid import uuid4

from job_cards.models import JobCard
from job_cards.operations import lock_owned_job
from workshops.models import Technician
from workshops.technician_queries import technician_workloads
from workshops.technicians import TechnicianForm, create_technician, set_technician_status

from .input_schema import QUERY, RECORD_ID, object_schema
from .job_tool_inputs import JOB_SELECTOR
from .job_tools import _job_option, _jobs, _select_job
from .operation_helpers import check_snapshot, enum, integer, listed, pick, selectors, simple_search, spec
from .results import PreparedWrite, ToolError, tool_result


SELECTOR = selectors('technician_id')
SPECIALIZATION = enum(Technician.Specialization.values)
FIELDS = {'full_name': {'type': 'string', 'maxLength': 160}, 'phone': {'type': 'string', 'maxLength': 32},
          'email': {'type': 'string', 'maxLength': 254}, 'specialization': SPECIALIZATION, 'experience_years': integer(0, 80)}
AVAILABILITY = 'Active workload is recorded. Physical availability is unknown.'


def record(technician, *, private=False):
    data = {
        'id': technician.pk, 'full_name': technician.full_name, 'specialization': technician.get_specialization_display(),
        'experience_years': technician.experience_years, 'active': technician.is_active,
    }
    if hasattr(technician, 'active_jobs'):
        data['active_jobs'] = technician.active_jobs
    if private:
        data.update(phone=technician.phone, email=technician.email)
    return data


def _search(rows, query):
    return simple_search(rows, query, 'full_name', 'specialization')


def _pick(workshop, arguments, *, lock=False, workload=False):
    rows = technician_workloads(workshop) if workload else workshop.technicians.all()
    rows = rows.order_by('full_name', 'pk')
    if lock:
        rows = rows.select_for_update(no_key=True)
    return pick(rows, arguments, 'technician_id', 'technician', record, search=_search)


def search_technicians(workshop, arguments):
    rows = technician_workloads(workshop)
    if query := arguments.get('query', '').strip():
        rows = _search(rows, query)
    if 'specialization' in arguments:
        rows = rows.filter(specialization=arguments['specialization'])
    if 'active' in arguments or arguments.get('sort') == 'workload':
        rows = rows.filter(is_active=arguments.get('active', True))
    order = ('active_jobs', 'full_name', 'pk') if arguments.get('sort') == 'workload' else ('full_name', 'pk')
    result = listed('search_technicians', rows.order_by(*order), record, 'technicians', ambiguous=True)
    if arguments.get('sort') == 'workload':
        result['message'] += ' ' + AVAILABILITY
    return result


def get_technician_details(workshop, arguments):
    tech = _pick(workshop, arguments, workload=True)
    return tool_result('get_technician_details', AVAILABILITY, data={'technician': record(tech, private=True)})


def count_technicians(workshop, arguments):
    rows = workshop.technicians.filter(is_active=arguments.get('active', True))
    if 'specialization' in arguments:
        rows = rows.filter(specialization=arguments['specialization'])
    count = rows.count()
    return tool_result('count_technicians', f'{count} technicians match.', data={'count': count})


def list_technician_jobs(workshop, arguments):
    tech = _pick(workshop, arguments, workload=True)
    jobs = _jobs(workshop).filter(technician=tech)
    if 'status' in arguments:
        jobs = jobs.filter(status=arguments['status'])
    result = listed('list_technician_jobs', jobs, _job_option, 'assigned jobs')
    result['data']['technician'] = record(tech)
    return result


def _profile(technician):
    return {key: getattr(technician, key) for key in FIELDS}


def _validate(data, technician=None):
    form = TechnicianForm(data, instance=technician)
    if not form.is_valid():
        raise ToolError('invalid_input', 'Check the technician profile.',
                        field_errors={key: list(values) for key, values in form.errors.items()})
    return {key: form.cleaned_data[key] for key in FIELDS}


def prepare_create(workshop, arguments):
    profile = _validate({'experience_years': 0, **arguments})
    same = workshop.technicians.filter(full_name__iexact=profile['full_name'], phone=profile['phone'])
    if same.exists():
        raise ToolError('possible_duplicate', 'A technician already has this name and phone number.')
    return PreparedWrite({'profile': profile, 'token': str(uuid4())}, {'technician': profile, 'action': 'Create technician profile'})


def apply_create(workshop, operation):
    profile = _validate(operation['profile'])
    if workshop.technicians.filter(full_name__iexact=profile['full_name'], phone=profile['phone']).exists():
        raise ToolError('possible_duplicate', 'A technician now has this name and phone number.')
    tech, _ = create_technician(workshop.owner, submission_token=operation['token'], profile=profile)
    return tool_result('create_technician', 'Technician profile created.', data={'technician': record(tech)})


def prepare_update(workshop, arguments):
    tech = _pick(workshop, arguments)
    before = _profile(tech)
    proposed = _validate({**before, **arguments['changes']}, tech)
    changes = {key: value for key, value in proposed.items() if before[key] != value}
    if not changes:
        raise ToolError('no_changes', 'The technician already has this profile.')
    return PreparedWrite({'id': tech.pk, 'before': before, 'changes': changes},
                         {'technician': record(tech), 'before': before, 'changes': changes})


def apply_update(workshop, operation):
    tech = _pick(workshop, {'technician_id': operation['id']}, lock=True)
    check_snapshot(_profile(tech), operation['before'])
    _validate({**operation['before'], **operation['changes']}, tech)
    tech.save(update_fields=[*operation['changes'], 'updated_at'])
    return tool_result('update_technician', 'Technician profile updated.', data={'technician': record(tech)})


def prepare_status(workshop, arguments):
    tech = _pick(workshop, arguments)
    if tech.is_active == arguments['active']:
        raise ToolError('no_changes', 'The technician already has this active status.')
    return PreparedWrite({'id': tech.pk, 'before': record(tech), 'active': arguments['active']},
                         {'technician': record(tech), 'new_status': 'Active' if arguments['active'] else 'Inactive',
                          'assignment_history': 'Existing assignments will be kept.'})


def apply_status(workshop, operation):
    tech = _pick(workshop, {'technician_id': operation['id']}, lock=True)
    check_snapshot(record(tech), operation['before'])
    tech = set_technician_status(workshop.owner, tech.pk, active=operation['active'])
    return tool_result('set_technician_status', 'Technician status updated.', data={'technician': record(tech)})


def _assignment(job):
    return record(job.technician) if job.technician_id else None


def prepare_assignment(workshop, arguments):
    job = _select_job(_jobs(workshop).select_related('technician'), arguments)
    selection = {key: value for key, value in {
        'technician_id': arguments.get('technician_id'), 'query': arguments.get('technician_query'),
    }.items() if value is not None}
    remove = arguments.get('remove', False)
    if remove and selection:
        raise ToolError('invalid_input', 'Choose either one technician or removal of the assignment.')
    technician = None if remove else _pick(workshop, selection)
    if technician and not technician.is_active:
        raise ToolError('invalid_input', 'Choose an active technician.')
    if (technician.pk if technician else None) == job.technician_id:
        raise ToolError('no_changes', 'This job already has that assignment.')
    proposed = record(technician) if technician else None
    snapshot = _job_option(job)
    return PreparedWrite({'job': snapshot, 'old': _assignment(job), 'new': proposed},
                         {'job_card': snapshot, 'previous_technician': _assignment(job), 'proposed_technician': proposed or 'Unassigned'})


def apply_assignment(workshop, operation):
    job = lock_owned_job(workshop.owner, operation['job']['id'])
    check_snapshot(_job_option(job), operation['job'])
    check_snapshot(_assignment(job), operation['old'])
    proposed = operation['new']
    tech = _pick(workshop, {'technician_id': proposed['id']}, lock=True) if proposed else None
    if tech:
        check_snapshot(record(tech), proposed)
    job.technician = tech
    job.save(update_fields=['technician', 'updated_at'], actor=workshop.owner)
    data = {'job_card': _job_option(job)}
    if tech:
        data['technician'] = record(tech)
    return tool_result('assign_technician', 'Technician assignment updated.', data=data)


TOOLS = {
    'search_technicians': spec(search_technicians, 'Find technicians by name, active status or specialization. Sort by workload to suggest a technician with fewer active jobs; physical availability is unknown.',
                               {'query': QUERY, 'specialization': SPECIALIZATION, 'active': {'type': 'boolean'}, 'sort': enum(('name', 'workload'))}),
    'get_technician_details': spec(get_technician_details, 'Read a technician profile and current workload.', SELECTOR),
    'count_technicians': spec(count_technicians, 'Count active technicians by default, optionally by specialization.',
                              {'active': {'type': 'boolean'}, 'specialization': SPECIALIZATION}),
    'list_technician_jobs': spec(list_technician_jobs, 'List jobs assigned to one technician, optionally by status.',
                                 {**SELECTOR, 'status': enum(JobCard.Status.values)}),
    'create_technician': spec(prepare_create, 'Propose a new technician profile.', FIELDS, ('full_name', 'phone', 'specialization'), apply=apply_create),
    'update_technician': spec(prepare_update, 'Propose edits to a technician profile.', {**SELECTOR, 'changes': object_schema(FIELDS, minProperties=1)},
                              ('changes',), apply=apply_update),
    'set_technician_status': spec(prepare_status, 'Propose activation or deactivation while preserving assigned jobs.',
                                  {**SELECTOR, 'active': {'type': 'boolean'}}, ('active',), apply=apply_status),
    'assign_technician': spec(prepare_assignment, 'Propose assignment or reassignment to one active technician, or set remove=true to unassign.',
                               {**JOB_SELECTOR, 'technician_id': RECORD_ID, 'technician_query': QUERY, 'remove': {'type': 'boolean'}}, apply=apply_assignment),
}
