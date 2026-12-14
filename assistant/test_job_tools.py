import json
from copy import deepcopy
from datetime import datetime, timedelta, timezone as datetime_timezone
from unittest.mock import patch

from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.test import TestCase
from django.utils import timezone

from accounts.models import User
from customers.models import WorkshopCustomer
from job_cards.models import JobCard
from vehicles.models import Vehicle
from workshops.models import Workshop

from .job_tool_inputs import JOB_TOOL_PARAMETERS
from .models import ToolConfirmation
from .tools import TOOLS, confirm_tool, execute_tool


class JobToolTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username='job-tool-owner', role=User.Role.WORKSHOP_ADMIN)
        cls.other_owner = User.objects.create_user(username='job-tool-other', role=User.Role.WORKSHOP_ADMIN)
        cls.workshop = Workshop.objects.create(owner=cls.owner, name='Job Tool Workshop')
        cls.other_workshop = Workshop.objects.create(owner=cls.other_owner, name='Other Job Tool Workshop')
        cls.customer = WorkshopCustomer.objects.create(workshop=cls.workshop, full_name='Morgan Smith', phone='01712345678')
        cls.second_customer = WorkshopCustomer.objects.create(workshop=cls.workshop, full_name='Morgan Jones', phone='01712345679')
        cls.foreign_customer = WorkshopCustomer.objects.create(workshop=cls.other_workshop, full_name='Morgan Private', phone='01712345680')
        cls.vehicle = Vehicle.objects.create(workshop=cls.workshop, customer=cls.customer, registration_number='DHAKA-6612', make='Toyota', model='Corolla')
        cls.second_vehicle = Vehicle.objects.create(workshop=cls.workshop, customer=cls.customer, registration_number='DHAKA-6613', make='Toyota', model='Yaris')
        cls.other_customer_vehicle = Vehicle.objects.create(workshop=cls.workshop, customer=cls.second_customer, registration_number='DHAKA-7640', make='Honda', model='Civic')
        cls.foreign_vehicle = Vehicle.objects.create(workshop=cls.other_workshop, customer=cls.foreign_customer, registration_number='OTHER-6612', make='Toyota', model='Corolla')
        cls.start = datetime(2026, 12, 1, 10, 30, tzinfo=datetime_timezone.utc)
        cls.job = JobCard.objects.create(
            workshop=cls.workshop, customer=cls.customer, vehicle=cls.vehicle, complaint='Inspect a rattle',
            diagnosis='Check exhaust', work_description='Tightened bracket', notes='Call before pickup', created_at=cls.start,
        )
        cls.diagnosing = JobCard.objects.create(
            workshop=cls.workshop, customer=cls.customer, vehicle=cls.vehicle, complaint='Inspect brakes',
            status=JobCard.Status.DIAGNOSING, created_at=cls.start + timedelta(days=1),
        )
        cls.in_progress = JobCard.objects.create(
            workshop=cls.workshop, customer=cls.second_customer, vehicle=cls.other_customer_vehicle,
            complaint='Oil change', status=JobCard.Status.IN_PROGRESS, created_at=cls.start + timedelta(days=2),
        )
        cls.completed = JobCard.objects.create(
            workshop=cls.workshop, customer=cls.customer, vehicle=cls.vehicle, complaint='Completed visit',
            status=JobCard.Status.COMPLETED, created_at=cls.start + timedelta(days=3),
        )
        cls.foreign = JobCard.objects.create(
            workshop=cls.other_workshop, customer=cls.foreign_customer, vehicle=cls.foreign_vehicle, complaint='Private complaint',
        )

    def setUp(self):
        self.create_arguments = {'customer_id': self.customer.pk, 'vehicle_id': self.vehicle.pk, 'complaint': 'New check-in'}

    def run_tool(self, action, arguments):
        return execute_tool(self.owner, action, arguments)

    def approve(self, preview, *, user=None, operation=None, approved=True):
        confirmation = preview['confirmation']
        return confirm_tool(
            self.owner if user is None else user, confirmation['id'],
            confirmation['operation'] if operation is None else operation, approved=approved,
        )

    def test_each_new_tool_exposes_an_explicit_schema(self):
        self.assertEqual(len(JOB_TOOL_PARAMETERS), 7)
        for action, schema in JOB_TOOL_PARAMETERS.items():
            with self.subTest(action=action):
                self.assertEqual(TOOLS[action].parameters, schema)
                self.assertEqual(schema['type'], 'object')
                self.assertFalse(schema['additionalProperties'])
                json.dumps(schema)
        self.assertNotIn('confirm_tool', TOOLS)

    def test_vehicle_search_supports_ids_registration_make_model_and_customer(self):
        for arguments in (
            {'vehicle_id': self.vehicle.pk}, {'query': 'dhaka-6612'}, {'query': 'corolla'},
            {'make': 'Toyota', 'model': 'Corolla'}, {'customer_id': self.customer.pk, 'registration_number': '6612'},
            {'customer_name': 'Morgan Smith', 'registration_number': '6612'},
        ):
            with self.subTest(arguments=arguments):
                result = self.run_tool('search_vehicles', arguments)
                self.assertTrue(result['success'])
                self.assertFalse(result['confirmation_required'])
                self.assertEqual([row['id'] for row in result['data']['matches']], [self.vehicle.pk])
                self.assertEqual(result['data']['matches'][0]['customer']['id'], self.customer.pk)
        result = self.run_tool('search_vehicles', {'query': 'Toyota'})
        self.assertEqual([row['id'] for row in result['ambiguous_matches']], [self.vehicle.pk, self.second_vehicle.pk])
        self.assertEqual(self.run_tool('search_vehicles', {'query': 'unlisted'})['data']['matches'], [])
        self.assertFalse(ToolConfirmation.objects.exists())

    def test_job_search_reuses_status_check_in_dates_reference_and_customer_filters(self):
        for arguments, expected in (
            ({'job_id': self.job.pk}, [self.job.pk]),
            ({'reference': self.job.reference.lower()}, [self.job.pk]),
            ({'query': self.diagnosing.reference}, [self.diagnosing.pk]),
            ({'customer_id': self.second_customer.pk}, [self.in_progress.pk]),
            ({'customer_name': 'Morgan Smith', 'status': 'diagnosing'}, [self.diagnosing.pk]),
            ({'registration_number': '6612', 'date_from': '2026-12-01', 'date_to': '2026-12-02'}, [self.diagnosing.pk, self.job.pk]),
            ({'date_from': '2026-12-02', 'date_to': '2026-12-02'}, [self.diagnosing.pk]),
        ):
            with self.subTest(arguments=arguments):
                result = self.run_tool('search_job_cards', arguments)
                self.assertTrue(result['success'])
                self.assertEqual([row['id'] for row in result['data']['matches']], expected)
        for arguments in ({'date_from': '2026-12-04', 'date_to': '2026-12-01'}, {'date_from': '2026-02-30'},
                          {'status': 'invalid'}, {'reference': 'JC-99999999999999999999'}):
            with self.subTest(arguments=arguments):
                self.assertEqual(self.run_tool('search_job_cards', arguments)['code'], 'invalid_input')

    def test_search_is_bounded_without_per_record_queries(self):
        JobCard.objects.bulk_create([
            JobCard(workshop=self.workshop, customer=self.customer, vehicle=self.vehicle, complaint=f'Check {index}')
            for index in range(25)
        ])
        with self.assertNumQueries(3):
            result = self.run_tool('search_job_cards', {})
        self.assertEqual(len(result['data']['matches']), 20)
        self.assertTrue(result['data']['has_more'])
        self.assertEqual(len(result['ambiguous_matches']), 20)
        self.assertNotIn('notes', result['data']['matches'][0])

    def test_job_counts_and_details_reflect_actual_records(self):
        result = self.run_tool('count_job_cards', {})
        self.assertEqual(result['data']['counts'], {'total': 4, 'pending': 1, 'diagnosing': 1, 'in_progress': 1, 'completed': 1, 'active': 3})
        result = self.run_tool('get_job_card_details', {'reference': self.job.reference})
        job = result['data']['job_card']
        for key in ('reference', 'complaint', 'diagnosis', 'work_description', 'notes', 'status', 'estimated_completion', 'completed_at'):
            self.assertEqual(job[key], getattr(self.job, key))
        self.assertEqual(job['customer']['id'], self.customer.pk)
        self.assertEqual(job['vehicle']['id'], self.vehicle.pk)
        completed = self.run_tool('get_job_card_details', {'job_id': self.completed.pk})['data']['job_card']
        self.assertEqual(completed['completed_at'], self.completed.completed_at.isoformat())
        json.dumps(result)

    def test_single_job_tools_return_options_for_ambiguous_queries(self):
        for action, extra in (('get_job_card_details', {}), ('update_job_card', {'changes': {'notes': 'Note'}}),
                              ('update_job_status', {'status': 'completed'})):
            with self.subTest(action=action):
                result = self.run_tool(action, {'query': self.vehicle.registration_number, **extra})
                self.assertEqual(result['code'], 'ambiguous')
                self.assertEqual({row['id'] for row in result['ambiguous_matches']}, {self.job.pk, self.diagnosing.pk, self.completed.pk})
                self.assertFalse(result['confirmation_required'])
        self.assertFalse(ToolConfirmation.objects.exists())

    def test_scoped_reads_exclude_foreign_records_and_inconsistent_relationships(self):
        Vehicle.objects.filter(pk=self.second_vehicle.pk).update(customer=self.foreign_customer)
        JobCard.objects.filter(pk=self.diagnosing.pk).update(customer=self.second_customer)
        query = self.run_tool('search_vehicles', {'make': 'Toyota'})
        self.assertEqual([row['id'] for row in query['data']['matches']], [self.vehicle.pk])
        query = self.run_tool('search_job_cards', {})
        self.assertEqual({row['id'] for row in query['data']['matches']}, {self.job.pk, self.completed.pk, self.in_progress.pk})
        self.assertEqual(self.run_tool('count_job_cards', {})['data']['counts']['total'], 3)
        for job_id in (self.foreign.pk, self.diagnosing.pk):
            self.assertEqual(self.run_tool('get_job_card_details', {'job_id': job_id})['code'], 'not_found')
            self.assertEqual(self.run_tool('update_job_status', {'job_id': job_id, 'status': 'completed'})['code'], 'not_found')

    def test_create_previews_explicit_fields_and_uses_existing_form_rules(self):
        arguments = {
            **self.create_arguments, 'complaint': ' New noise ', 'diagnosis': 'Inspect mount',
            'work_description': 'Inspect fasteners', 'notes': 'Owner waiting', 'estimated_completion': '2026-12-18T13:30:00+06:00',
        }
        preview = self.run_tool('create_job_card', arguments)
        self.assertFalse(preview['success'])
        self.assertTrue(preview['confirmation_required'])
        self.assertEqual(preview['data']['preview']['fields']['status'], JobCard.Status.PENDING)
        self.assertEqual(preview['data']['preview']['fields']['estimated_completion'], '2026-12-18T07:30:00+00:00')
        self.assertEqual(self.workshop.job_cards.count(), 4)
        result = self.approve(preview)
        self.assertTrue(result['success'])
        job = self.workshop.job_cards.get(pk=result['data']['job_card']['id'])
        self.assertEqual((job.customer, job.vehicle, job.status), (self.customer, self.vehicle, JobCard.Status.PENDING))
        self.assertEqual((job.complaint, job.diagnosis, job.work_description, job.notes),
                         ('New noise', 'Inspect mount', 'Inspect fasteners', 'Owner waiting'))
        self.assertEqual(job.estimated_completion.isoformat(), '2026-12-18T07:30:00+00:00')
        self.assertIsNone(job.completed_at)
        self.assertEqual(self.approve(preview)['code'], 'confirmation_used')
        self.assertEqual(self.workshop.job_cards.count(), 5)

    def test_create_requires_missing_fields_and_supplies_no_unrequested_job_notes(self):
        for field in self.create_arguments:
            with self.subTest(field=field):
                result = self.run_tool('create_job_card', {key: value for key, value in self.create_arguments.items() if key != field})
                self.assertEqual(result['code'], 'missing_fields')
                self.assertIn(field, result['missing_fields'])
        result = self.run_tool('create_job_card', {**self.create_arguments, 'complaint': '  '})
        self.assertEqual(result['missing_fields'], ['complaint'])
        for extra, field in (({'diagnosis': False}, 'diagnosis'), ({'estimated_completion': '2026-02-30T10:30'}, 'estimated_completion')):
            result = self.run_tool('create_job_card', {**self.create_arguments, **extra})
            self.assertEqual(result['code'], 'invalid_input')
            self.assertIn(field, result['field_errors'])
        self.assertFalse(ToolConfirmation.objects.exists())
        result = self.approve(self.run_tool('create_job_card', self.create_arguments))
        job = result['data']['job_card']
        self.assertEqual((job['diagnosis'], job['work_description'], job['notes']), ('', '', ''))
        self.assertIsNone(job['estimated_completion'])

    def test_create_accepts_queries_but_never_chooses_ambiguous_customers_or_vehicles(self):
        result = self.run_tool('create_job_card', {'customer_query': 'Morgan', 'vehicle_id': self.vehicle.pk, 'complaint': 'Noise'})
        self.assertEqual(result['code'], 'ambiguous')
        self.assertEqual({row['id'] for row in result['ambiguous_matches']}, {self.customer.pk, self.second_customer.pk})
        result = self.run_tool('create_job_card', {'customer_query': 'Morgan Smith', 'vehicle_query': 'Toyota', 'complaint': 'Noise'})
        self.assertEqual(result['code'], 'ambiguous')
        self.assertEqual({row['id'] for row in result['ambiguous_matches']}, {self.vehicle.pk, self.second_vehicle.pk})
        self.assertFalse(ToolConfirmation.objects.exists())
        result = self.run_tool('create_job_card', {'customer_query': 'Morgan Smith', 'vehicle_query': 'Corolla', 'complaint': 'Noise'})
        self.assertTrue(self.approve(result)['success'])

    def test_create_rejects_foreign_ids_and_mismatched_local_relationships(self):
        for changes, code in (({'customer_id': self.foreign_customer.pk}, 'not_found'),
                              ({'vehicle_id': self.foreign_vehicle.pk}, 'not_found'),
                              ({'vehicle_id': self.other_customer_vehicle.pk}, 'invalid_input')):
            with self.subTest(changes=changes):
                result = self.run_tool('create_job_card', {**self.create_arguments, **changes})
                self.assertEqual(result['code'], code)
                self.assertFalse(result['confirmation_required'])
        self.assertFalse(ToolConfirmation.objects.exists())

    def test_create_revalidates_vehicle_ownership_after_preview(self):
        preview = self.run_tool('create_job_card', {**self.create_arguments, 'vehicle_id': self.second_vehicle.pk})
        self.second_vehicle.customer = self.second_customer
        self.second_vehicle.save(update_fields={'customer'})
        result = self.approve(preview)
        self.assertEqual(result['code'], 'invalid_input')
        self.assertIn('vehicle_id', result['field_errors'])
        self.assertEqual(self.workshop.job_cards.count(), 4)

    def test_duplicate_warning_allows_legitimate_repeat_service_and_excludes_completed_jobs(self):
        completed_service = self.run_tool('create_job_card', {**self.create_arguments, 'complaint': self.completed.complaint})
        self.assertNotIn('possible_duplicates', completed_service['data']['preview'])
        self.assertTrue(self.approve(completed_service)['success'])
        duplicate = self.run_tool('create_job_card', {**self.create_arguments, 'complaint': self.job.complaint.upper()})
        self.assertEqual([row['id'] for row in duplicate['data']['preview']['possible_duplicates']], [self.job.pk])
        self.assertTrue(self.approve(duplicate)['success'])

    def test_new_duplicate_after_preview_requires_review(self):
        first = self.run_tool('create_job_card', self.create_arguments)
        second = self.run_tool('create_job_card', self.create_arguments)
        self.assertTrue(self.approve(first)['success'])
        self.assertEqual(self.approve(second)['code'], 'duplicate_review_required')
        self.assertEqual(self.approve(second)['code'], 'confirmation_used')
        self.assertEqual(self.workshop.job_cards.count(), 5)

    def test_update_writes_approved_fields_and_keeps_unrelated_changes(self):
        preview = self.run_tool('update_job_card', {'reference': self.job.reference, 'changes': {
            'complaint': ' New complaint ', 'diagnosis': 'New diagnosis', 'notes': '', 'estimated_completion': '2026-12-19T09:00',
        }})
        self.assertEqual(preview['data']['preview']['before']['complaint'], self.job.complaint)
        self.assertEqual(preview['data']['preview']['changes']['complaint'], 'New complaint')
        self.job.work_description = ' Unrelated work edit. '
        self.job.status = JobCard.Status.DIAGNOSING
        self.job.save(update_fields={'work_description', 'status'})
        self.assertTrue(self.approve(preview)['success'])
        self.job.refresh_from_db()
        self.assertEqual((self.job.complaint, self.job.diagnosis, self.job.notes, self.job.work_description),
                         ('New complaint', 'New diagnosis', '', ' Unrelated work edit. '))
        self.assertEqual((self.job.status, self.job.customer, self.job.vehicle, self.job.created_at),
                         (JobCard.Status.DIAGNOSING, self.customer, self.vehicle, self.start))
        self.assertEqual(self.job.estimated_completion.isoformat(), '2026-12-19T09:00:00+00:00')
        clear = self.run_tool('update_job_card', {'job_id': self.job.pk, 'changes': {'estimated_completion': None}})
        self.assertIsNone(self.approve(clear)['data']['job_card']['estimated_completion'])

    def test_update_rejects_ownership_status_and_timestamps_and_detects_no_changes(self):
        for field in ('workshop', 'workshop_id', 'customer', 'customer_id', 'vehicle', 'vehicle_id',
                      'reference', 'created_at', 'completed_at', 'updated_at', 'status'):
            with self.subTest(field=field):
                result = self.run_tool('update_job_card', {'job_id': self.job.pk, 'changes': {field: 'forged'}})
                self.assertEqual(result['code'], 'invalid_input')
        result = self.run_tool('update_job_card', {'job_id': self.job.pk, 'changes': {'notes': self.job.notes}})
        self.assertEqual(result['code'], 'no_changes')
        self.assertEqual(self.run_tool('update_job_card', {'job_id': self.job.pk, 'changes': {}})['code'], 'missing_fields')
        self.assertFalse(ToolConfirmation.objects.exists())

    def test_stale_update_does_not_overwrite_the_same_field(self):
        preview = self.run_tool('update_job_card', {'job_id': self.job.pk, 'changes': {'notes': 'Approved note'}})
        self.job.notes = 'Newer note'
        self.job.save(update_fields={'notes'})
        self.assertEqual(self.approve(preview)['code'], 'stale_confirmation')
        self.job.refresh_from_db()
        self.assertEqual(self.job.notes, 'Newer note')

    def test_reassigned_job_requires_fresh_approval_for_edits_and_status(self):
        edit = self.run_tool('update_job_card', {'job_id': self.job.pk, 'changes': {'notes': 'Approved note'}})
        status = self.run_tool('update_job_status', {'job_id': self.job.pk, 'status': 'completed'})
        self.job.customer = self.second_customer
        self.job.vehicle = self.other_customer_vehicle
        self.job.save(update_fields={'customer', 'vehicle'})
        for preview in (edit, status):
            self.assertEqual(self.approve(preview)['code'], 'stale_confirmation')
        self.job.refresh_from_db()
        self.assertEqual((self.job.status, self.job.notes), (JobCard.Status.PENDING, 'Call before pickup'))

    def test_status_transitions_preserve_completion_time_and_unrelated_fields(self):
        preview = self.run_tool('update_job_status', {'job_id': self.job.pk, 'status': 'completed'})
        self.assertTrue(preview['confirmation_required'])
        self.job.notes = 'Note entered while waiting for approval'
        self.job.save(update_fields={'notes'})
        completed_at = timezone.now()
        with patch('django.utils.timezone.now', return_value=completed_at):
            self.assertTrue(self.approve(preview)['success'])
        self.job.refresh_from_db()
        self.assertEqual((self.job.status, self.job.completed_at, self.job.notes),
                         (JobCard.Status.COMPLETED, completed_at, 'Note entered while waiting for approval'))
        repeat = self.run_tool('update_job_status', {'job_id': self.job.pk, 'status': 'completed'})
        with patch('django.utils.timezone.now', return_value=completed_at + timedelta(minutes=1)):
            self.assertEqual(self.approve(repeat)['data']['job_card']['completed_at'], completed_at.isoformat())
        for status in ('in_progress', 'diagnosing', 'pending'):
            reopened = self.run_tool('update_job_status', {'job_id': self.job.pk, 'status': status})
            record = self.approve(reopened)['data']['job_card']
            self.assertEqual(record['status'], status)
            self.assertIsNone(record['completed_at'])

    def test_status_preview_rejects_a_newer_status_and_forbids_direct_timestamp_input(self):
        result = self.run_tool('update_job_status', {'job_id': self.job.pk, 'status': 'completed', 'completed_at': None})
        self.assertEqual(result['code'], 'invalid_input')
        stale = self.run_tool('update_job_status', {'job_id': self.job.pk, 'status': 'completed'})
        newer = self.run_tool('update_job_status', {'job_id': self.job.pk, 'status': 'diagnosing'})
        self.assertTrue(self.approve(newer)['success'])
        self.assertEqual(self.approve(stale)['code'], 'stale_confirmation')
        self.job.refresh_from_db()
        self.assertEqual(self.job.status, JobCard.Status.DIAGNOSING)
        self.assertIsNone(self.job.completed_at)

    def test_write_confirmation_is_bound_and_expires_after_ten_minutes(self):
        now = timezone.now()
        with patch('django.utils.timezone.now', return_value=now):
            preview = self.run_tool('create_job_card', self.create_arguments)
        self.assertEqual(ToolConfirmation.objects.get().expires_at, now + timedelta(minutes=10))
        modified = deepcopy(preview['confirmation']['operation'])
        modified['fields']['complaint'] = 'Different complaint'
        self.assertEqual(self.approve(preview, approved=False)['code'], 'approval_required')
        self.assertEqual(self.approve(preview, operation=modified)['code'], 'confirmation_mismatch')
        self.assertEqual(self.approve(preview, user=self.other_owner)['code'], 'invalid_confirmation')
        with patch('django.utils.timezone.now', return_value=now + timedelta(minutes=10)):
            self.assertEqual(self.approve(preview)['code'], 'confirmation_expired')
        self.assertEqual(self.workshop.job_cards.count(), 4)

    def test_confirmation_rolls_back_job_if_consumption_fails(self):
        preview = self.run_tool('create_job_card', self.create_arguments)
        with (patch.object(ToolConfirmation, 'save', side_effect=IntegrityError('Isolated job tool failure')),
              self.assertLogs('assistant.tools', level='WARNING')):
            result = self.approve(preview)
        self.assertEqual(result['code'], 'database_error')
        self.assertFalse(result['success'])
        self.assertEqual(self.workshop.job_cards.count(), 4)
        self.assertIsNone(ToolConfirmation.objects.get().consumed_at)
        self.assertTrue(self.approve(preview)['success'])

    def test_late_relationship_validation_failure_returns_a_structured_error(self):
        preview = self.run_tool('create_job_card', self.create_arguments)
        with patch.object(JobCard, 'save', side_effect=ValidationError('The selected vehicle no longer belongs to the customer.')):
            result = self.approve(preview)
        self.assertEqual(result['code'], 'invalid_input')
        self.assertIn('__all__', result['field_errors'])
        self.assertEqual(self.workshop.job_cards.count(), 4)

    def test_anonymous_customer_and_unsupported_roles_cannot_use_any_new_tools(self):
        customer_account = User.objects.create_user(username='job-tool-customer')
        technician = User.objects.create_user(username='job-tool-tech', role=User.Role.TECHNICIAN, is_staff=True, is_superuser=True)
        for user in (AnonymousUser(), customer_account, technician):
            for action in JOB_TOOL_PARAMETERS:
                with self.subTest(user=user, action=action):
                    self.assertEqual(execute_tool(user, action, {})['code'], 'forbidden')
        self.assertFalse(ToolConfirmation.objects.exists())
