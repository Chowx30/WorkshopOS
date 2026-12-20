from datetime import datetime, timezone as datetime_timezone

from django.core.exceptions import ValidationError
from django.db.models import Count, Q

from job_cards.forms import JobCardCreateForm, JobCardEditForm, JobFilterForm, JobStatusForm
from job_cards.models import JobCard
from job_cards.queries import filter_jobs, lock_job_rows, workshop_jobs
from vehicles.models import Vehicle

from .customer_tools import select_customer
from .input_schema import MAX_ID, MAX_MATCHES
from .job_tool_inputs import CUSTOMER_SELECTOR, EDIT_FIELDS, JOB_SELECTOR, VEHICLE_SELECTOR
from .results import PreparedWrite, ToolError, tool_result


class AssistantJobCreateForm(JobCardCreateForm):
    class Meta(JobCardCreateForm.Meta):
        fields = (*JobCardCreateForm.Meta.fields, 'diagnosis', 'work_description', 'notes')


def _customer_option(customer):
    return {'id': customer.pk, 'full_name': customer.full_name}


def _vehicle_info(vehicle):
    return {
        'id': vehicle.pk, 'registration_number': vehicle.registration_number, 'make': vehicle.make,
        'model': vehicle.model, 'year': vehicle.year, 'color': vehicle.color,
    }


def _vehicle_option(vehicle):
    return {**_vehicle_info(vehicle), 'customer': _customer_option(vehicle.customer)}


def _json_value(value):
    return value.isoformat() if isinstance(value, datetime) else value


def _job_fields(job, fields):
    return {field: _json_value(getattr(job, field)) for field in fields}


def _job_option(job):
    return {
        'id': job.pk, 'reference': job.reference, 'customer': _customer_option(job.customer),
        'vehicle': _vehicle_info(job.vehicle), 'status': job.status, 'status_label': job.get_status_display(),
        **_job_fields(job, ('estimated_completion', 'completed_at', 'created_at', 'updated_at')),
    }


def _options(queryset, describe):
    records = list(queryset[:MAX_MATCHES + 1])
    return [describe(record) for record in records[:MAX_MATCHES]], len(records) > MAX_MATCHES


def _search_result(action, queryset, describe, noun):
    options, has_more = _options(queryset, describe)
    if not options:
        message = f'No {noun} matched in your workshop.'
    elif len(options) == 1:
        message = f'Found one matching {noun} record.'
    else:
        message = f'Found multiple matching {noun} records. Use an ID to select one.'
    return tool_result(action, message, data={'matches': options, 'has_more': has_more}, ambiguous_matches=options if len(options) > 1 else ())


def _selector(arguments, fields):
    selected = fields.keys() & arguments.keys()
    if len(selected) > 1:
        raise ToolError('invalid_input', f'Provide only one of {", ".join(fields)}.',
                        field_errors={field: ['Choose one selector.'] for field in selected})
    if not selected:
        raise ToolError('missing_fields', f'Provide one of {", ".join(fields)}.', missing_fields=[next(iter(fields))])
    field = selected.pop()
    value = arguments[field]
    if isinstance(value, str):
        value = value.strip()
        if not value:
            raise ToolError('missing_fields', 'Enter a value for the selector.', missing_fields=[field])
    return field, value


def _positive_id(value):
    if value.isascii() and value.isdecimal() and 1 <= int(value) <= MAX_ID:
        return int(value)


def _vehicles(workshop):
    return Vehicle.objects.filter(workshop=workshop, customer__workshop=workshop).select_related('customer')


def _vehicle_search(queryset, query):
    match = (Q(registration_number__icontains=query) | Q(make__icontains=query)
             | Q(model__icontains=query) | Q(customer__full_name__icontains=query))
    if reference := _positive_id(query):
        match |= Q(pk=reference) | Q(customer_id=reference)
    return queryset.filter(match)


def search_vehicles(workshop, arguments):
    vehicles = _vehicles(workshop)
    filters = {field: value.strip() if isinstance(value, str) else value for field, value in arguments.items()}
    if not any(filters.values()):
        raise ToolError('missing_fields', 'Enter a vehicle ID or search filter.', missing_fields=['query'])
    for field, lookup in (
        ('vehicle_id', 'pk'), ('customer_id', 'customer_id'), ('registration_number', 'registration_number__icontains'),
        ('make', 'make__icontains'), ('model', 'model__icontains'), ('customer_name', 'customer__full_name__icontains'),
    ):
        if value := filters.get(field):
            vehicles = vehicles.filter(**{lookup: value})
    if query := filters.get('query'):
        vehicles = _vehicle_search(vehicles, query)
    return _search_result('search_vehicles', vehicles, _vehicle_option, 'vehicle')


def _clean_form(form, aliases=None):
    if form.is_valid():
        return form.cleaned_data
    aliases = aliases or {}
    errors = {aliases.get(field, field): list(messages) for field, messages in form.errors.items()}
    missing = [aliases.get(field, field) for field, messages in form.errors.as_data().items()
               if any(message.code == 'required' for message in messages)]
    raise ToolError('missing_fields' if missing else 'invalid_input', 'Check the job card information.', missing_fields=missing, field_errors=errors)


def _jobs(workshop):
    return workshop_jobs(workshop).select_related('customer', 'vehicle')


def _summary_jobs(queryset):
    return queryset.defer('complaint', 'diagnosis', 'work_description', 'notes')


def _job_search(queryset, arguments):
    if 'job_id' in arguments:
        queryset = queryset.filter(pk=arguments['job_id'])
    if 'reference' in arguments:
        reference = _positive_id(arguments['reference'].strip().upper().removeprefix('JC-'))
        if reference is None:
            raise ToolError('invalid_input', 'Enter a valid job card reference.', field_errors={'reference': ['Use a reference such as JC-000001.']})
        queryset = queryset.filter(pk=reference)
    for field, lookup in (('customer_id', 'customer_id'), ('customer_name', 'customer__full_name__icontains'),
                          ('registration_number', 'vehicle__registration_number__icontains')):
        if field in arguments:
            value = arguments[field]
            queryset = queryset.filter(**{lookup: value.strip() if isinstance(value, str) else value})
    form = JobFilterForm({**arguments, 'q': arguments.get('query', '')})
    return filter_jobs(queryset, _clean_form(form, {'q': 'query'}))


def search_job_cards(workshop, arguments):
    return _search_result('search_job_cards', _job_search(_summary_jobs(_jobs(workshop)), arguments), _job_option, 'job card')


def _get_job(jobs, job_id):
    job = jobs.filter(pk=job_id).first()
    if job is None:
        raise ToolError('not_found', 'No job card matched in your workshop.')
    return job


def _select_job(jobs, arguments):
    field, value = _selector(arguments, JOB_SELECTOR)
    if field == 'job_id':
        return _get_job(jobs, value)
    options, has_more = _options(_job_search(_summary_jobs(jobs), {field: value}), _job_option)
    if not options:
        raise ToolError('not_found', 'No job card matched in your workshop.')
    if len(options) > 1:
        raise ToolError('ambiguous', 'Multiple job cards matched. Choose a job card ID.', ambiguous_matches=options, data={'has_more': has_more})
    return _get_job(jobs, options[0]['id'])


def _details(job):
    return {**_job_option(job), **_job_fields(job, ('complaint', 'diagnosis', 'work_description', 'notes'))}


def get_job_card_details(workshop, arguments):
    job = _select_job(_jobs(workshop), arguments)
    return tool_result('get_job_card_details', 'Job card details found.', data={'job_card': _details(job)})


def count_job_cards(workshop, arguments):
    counts = workshop_jobs(workshop).aggregate(total=Count('pk'), **{
        status.value: Count('pk', filter=Q(status=status)) for status in JobCard.Status
    })
    counts['active'] = counts['total'] - counts[JobCard.Status.COMPLETED]
    return tool_result('count_job_cards', 'Counted workshop job cards.', data={'counts': counts})


def _select_vehicle(workshop, customer_id, field, value):
    vehicles = _vehicles(workshop)
    if field == 'vehicle_id':
        vehicle = vehicles.filter(pk=value).first()
        if vehicle is None:
            raise ToolError('not_found', 'No vehicle matched in your workshop.')
        if vehicle.customer_id != customer_id:
            raise ToolError('invalid_input', 'The vehicle belongs to a different customer.', field_errors={'vehicle_id': ['Select this customer’s vehicle.']})
        return vehicle.pk
    options, has_more = _options(_vehicle_search(vehicles.filter(customer_id=customer_id), value), _vehicle_option)
    if not options:
        raise ToolError('not_found', 'No vehicle matched for this customer in your workshop.')
    if len(options) > 1:
        raise ToolError('ambiguous', 'Multiple vehicles matched. Choose a vehicle ID.', ambiguous_matches=options, data={'has_more': has_more})
    return options[0]['id']


def _clean_job_form(form):
    try:
        _clean_form(form, {'customer': 'customer_id', 'vehicle': 'vehicle_id'})
        job = form.instance
        if job.estimated_completion is not None:
            job.estimated_completion = job.estimated_completion.astimezone(datetime_timezone.utc)
    except OverflowError as error:
        raise ToolError('invalid_input', 'Enter an estimated completion within the supported date range.',
                        field_errors={'estimated_completion': ['Use a date within the supported range.']}) from error


def _new_job(workshop, customer_id, vehicle_id, fields):
    form = AssistantJobCreateForm({**fields, 'customer': customer_id, 'vehicle': vehicle_id}, workshop=workshop)
    _clean_job_form(form)
    return form.save(commit=False)


def _possible_duplicates(workshop, job):
    candidates = _summary_jobs(_jobs(workshop)).filter(
        customer_id=job.customer_id, vehicle_id=job.vehicle_id, complaint__iexact=job.complaint,
    ).exclude(status=JobCard.Status.COMPLETED).order_by('-pk')
    return _options(candidates, _job_option)


def create_job_card(workshop, arguments):
    customer_field, customer_value = _selector(arguments, CUSTOMER_SELECTOR)
    vehicle_field, vehicle_value = _selector(arguments, VEHICLE_SELECTOR)
    customer = select_customer(workshop.customers.all(), {'query' if customer_field == 'customer_query' else 'customer_id': customer_value})
    vehicle_id = _select_vehicle(workshop, customer.pk, vehicle_field, vehicle_value)
    fields = {field: arguments[field] for field in EDIT_FIELDS if field in arguments}
    fields['status'] = arguments.get('status', JobCard.Status.PENDING)
    job = _new_job(workshop, customer.pk, vehicle_id, fields)
    duplicates, has_more = _possible_duplicates(workshop, job)
    validated = _job_fields(job, (*EDIT_FIELDS, 'status'))
    preview = {'customer': _customer_option(customer), 'vehicle': _vehicle_option(job.vehicle), 'fields': validated}
    if duplicates:
        preview.update(possible_duplicates=duplicates, has_more_duplicates=has_more,
                       warning='An active job has the same complaint for this vehicle. Confirm if this is a separate service job.')
    return PreparedWrite({
        'customer_id': customer.pk, 'vehicle_id': vehicle_id, 'fields': validated,
        'reviewed_duplicate_ids': [record['id'] for record in duplicates],
    }, preview)


def apply_create_job_card(workshop, operation):
    job = _new_job(workshop, operation['customer_id'], operation['vehicle_id'], operation['fields'])
    if _job_fields(job, (*EDIT_FIELDS, 'status')) != operation['fields']:
        raise ToolError('stale_confirmation', 'The validated job details changed. Request a new preview.')
    duplicates, has_more = _possible_duplicates(workshop, job)
    if {record['id'] for record in duplicates} - set(operation['reviewed_duplicate_ids']):
        raise ToolError('duplicate_review_required', 'A new possible duplicate was found. Request a fresh preview to review it.',
                        data={'possible_duplicates': duplicates, 'has_more': has_more})
    try:
        job.save(actor=workshop.owner)
    except ValidationError as error:
        # The model checks related records again under a lock during creation.
        raise ToolError('invalid_input', 'Check the customer and vehicle before trying again.',
                        field_errors={'__all__': error.messages}) from error
    return tool_result('create_job_card', 'Job card created.', data={'job_card': _details(job)})


def _validate_edit(job, changes):
    original = {field: getattr(job, field) for field in EDIT_FIELDS}
    form = JobCardEditForm({**original, **changes, 'status': job.status}, instance=job)
    _clean_job_form(form)
    # Restore fields outside the requested changes after the full form validates.
    for field in original.keys() - changes.keys():
        setattr(job, field, original[field])
    return _job_fields(job, changes)


def _job_operation(job, before, **requested):
    # Bind the approval to the customer and vehicle shown in its preview.
    return {'job_id': job.pk, 'before': {**_job_fields(job, ('customer_id', 'vehicle_id')), **before}, **requested}


def update_job_card(workshop, arguments):
    job = _select_job(_jobs(workshop), arguments)
    requested = arguments['changes']
    original = _job_fields(job, requested)
    fields = _validate_edit(job, requested)
    changes = {field: value for field, value in fields.items() if original[field] != value}
    if not changes:
        raise ToolError('no_changes', 'The job card already has those details.')
    before = {field: original[field] for field in changes}
    return PreparedWrite(_job_operation(job, before, changes=changes), {
        'job_card': _job_option(job), 'changes': changes, 'before': before,
    })


def _locked_current_job(workshop, operation):
    job = _get_job(lock_job_rows(_jobs(workshop)), operation['job_id'])
    if _job_fields(job, operation['before']) != operation['before']:
        raise ToolError('stale_confirmation', 'The job card changed after the preview. Request a new preview.')
    return job


def apply_update_job_card(workshop, operation):
    job = _locked_current_job(workshop, operation)
    changes = operation['changes']
    if _validate_edit(job, changes) != changes:
        raise ToolError('stale_confirmation', 'The validated job details changed. Request a new preview.')
    job.save(update_fields={*changes, 'updated_at'}, actor=workshop.owner)
    return tool_result('update_job_card', 'Job card updated.', data={'job_card': _details(job)})


def update_job_status(workshop, arguments):
    job = _select_job(_jobs(workshop), arguments)
    before = _job_fields(job, ('status', 'completed_at'))
    preview = _job_option(job)
    status = _clean_form(JobStatusForm({'status': arguments['status']}, instance=job))['status']
    if status != job.status and status in (JobCard.Status.IN_PROGRESS, JobCard.Status.COMPLETED):
        from quotations.services import require_repair_approval
        require_repair_approval(job)
    return PreparedWrite(_job_operation(job, before, status=status), {
        'job_card': preview, 'before': before, 'changes': {'status': status},
    })


def apply_update_job_status(workshop, operation):
    job = _locked_current_job(workshop, operation)
    form = JobStatusForm({'status': operation['status']}, instance=job)
    _clean_form(form)
    job = form.save(actor=workshop.owner)
    return tool_result('update_job_status', 'Job card status updated.', data={'job_card': _details(job)})
