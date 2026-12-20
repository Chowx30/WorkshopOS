from uuid import uuid4

from django.utils import timezone

from job_cards.models import JobCard
from job_cards.operations import add_customer_progress, lock_owned_job
from job_cards.queries import completed_service_jobs

from .input_schema import RECORD_ID
from .job_tool_inputs import ESTIMATE, JOB_SELECTOR
from .job_tools import _job_option, _jobs, _select_job, apply_update_job_card, update_job_card
from .operation_helpers import DATE_RANGE, check_snapshot, date_filter, enum, filter_day, listed, local_stamp, spec, today
from .results import PreparedWrite, ToolError, tool_result
from .technician_tools import record as technician_record


def list_repairs(workshop, arguments):
    jobs = _jobs(workshop)
    if 'vehicle_id' in arguments:
        jobs = jobs.filter(vehicle_id=arguments['vehicle_id'])
    view = arguments.get('view', 'active')
    if view == 'completed':
        jobs = date_filter(completed_service_jobs(jobs), 'completed_at', arguments)
    else:
        jobs = jobs.exclude(status=JobCard.Status.COMPLETED)
        if view == 'unassigned':
            jobs = jobs.filter(technician__isnull=True)
        elif view == 'overdue':
            jobs = jobs.filter(estimated_completion__lt=timezone.now())
        elif view == 'finishing_today':
            jobs = filter_day(jobs, 'estimated_completion', today())
        jobs = date_filter(jobs, 'estimated_completion', arguments)
    return listed('list_repairs', jobs, _job_option, 'repair jobs', ambiguous=True)


def get_job_technician(workshop, arguments):
    job = _select_job(_jobs(workshop).select_related('technician'), arguments)
    result = {'job_card': _job_option(job)}
    if job.technician_id:
        result['technician'] = technician_record(job.technician)
    return tool_result('get_job_technician', 'Technician assignment is on screen.' if job.technician_id else 'This job is unassigned.', data=result)


def get_repair_timeline(workshop, arguments):
    job = _select_job(_jobs(workshop), arguments)
    result = listed('get_repair_timeline', job.timeline_events.order_by('-created_at', '-pk'), lambda event: {
        'event': event.get_kind_display(), 'event_at': local_stamp(event.created_at), 'update': event.message,
        'customer_visible': event.customer_visible,
    }, 'recent timeline events')
    result['data']['job_card'] = _job_option(job)
    return result


def prepare_progress(workshop, arguments):
    job = _select_job(_jobs(workshop), arguments)
    message = arguments['message'].strip()
    if not message:
        raise ToolError('missing_fields', 'Enter the customer-visible update text.', missing_fields=['message'])
    summary = _job_option(job)
    return PreparedWrite({'job': summary, 'message': message, 'token': str(uuid4())},
                         {'job_card': summary, 'customer_visible': True, 'update': message,
                          'action': 'Publish this in-app update to the linked customer'})


def apply_progress(workshop, operation):
    job = lock_owned_job(workshop.owner, operation['job']['id'])
    check_snapshot(_job_option(job), operation['job'])
    event, _ = add_customer_progress(workshop.owner, job.pk, message=operation['message'], token=operation['token'])
    return tool_result('publish_customer_update', 'Customer-visible update published in WorkshopOS.',
                       data={'job_card': _job_option(job), 'update': event.message})


def prepare_estimate(workshop, arguments):
    return update_job_card(workshop, {**{k: v for k, v in arguments.items() if k in JOB_SELECTOR},
                                      'changes': {'estimated_completion': arguments['estimated_completion']}})


def apply_estimate(workshop, operation):
    result = apply_update_job_card(workshop, operation)
    result.update(action='set_estimated_completion', message='Estimated completion updated.')
    return result


TOOLS = {
    'list_repairs': spec(list_repairs, 'List active, unassigned, overdue, finishing today, or completed repairs. Dates apply to completion or the estimate.',
                         {'vehicle_id': RECORD_ID, 'view': enum(('active', 'unassigned', 'overdue', 'finishing_today', 'completed')), **DATE_RANGE}),
    'get_job_technician': spec(get_job_technician, 'Read the assigned technician for a Job Card.', JOB_SELECTOR),
    'get_repair_timeline': spec(get_repair_timeline, 'Show recent authorized Job Card timeline events and published updates.', JOB_SELECTOR),
    'publish_customer_update': spec(prepare_progress, 'Propose an explicitly customer-visible in-app progress update. Never claim a notification was sent.',
                                    {**JOB_SELECTOR, 'message': {'type': 'string', 'maxLength': 2000}}, ('message',), apply=apply_progress),
    'set_estimated_completion': spec(prepare_estimate, 'Propose changing the estimated completion using ISO date-time with a Dhaka offset, or null to clear.',
                                     {**JOB_SELECTOR, 'estimated_completion': ESTIMATE}, ('estimated_completion',), apply=apply_estimate),
}
