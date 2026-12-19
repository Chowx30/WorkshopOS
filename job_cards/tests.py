from datetime import datetime, timedelta, timezone as dt_timezone
from unittest.mock import patch
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.test import Client, TestCase
from django.urls import resolve, reverse
from django.utils import timezone

from customers.models import WorkshopCustomer
from vehicles.models import Vehicle
from workshops.models import Workshop

from .forms import JobCardCreateForm, JobCardEditForm, JobStatusForm
from .models import JobCard
from .queries import job_summary
from .views import JobCardCreateView, JobCardDetailView, JobCardListView, JobCardUpdateView, JobStatusUpdateView

User = get_user_model()


class JobFixtures(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username='job-owner', role='workshop_admin')
        cls.other_owner = User.objects.create_user(username='job-other-owner', role='workshop_admin')
        cls.workshop = Workshop.objects.create(owner=cls.owner, name='Job workshop A')
        cls.other_workshop = Workshop.objects.create(owner=cls.other_owner, name='Job workshop B')
        cls.customer = WorkshopCustomer.objects.create(workshop=cls.workshop, full_name='Maya Rahman', phone='01712345678', email='maya@example.com')
        cls.second_customer = WorkshopCustomer.objects.create(workshop=cls.workshop, full_name='Samir Khan', phone='01712345679')
        cls.other_customer = WorkshopCustomer.objects.create(workshop=cls.other_workshop, full_name='Private Customer', phone='01712345670')
        cls.vehicle = Vehicle.objects.create(workshop=cls.workshop, customer=cls.customer, registration_number='DHAKA-1234', make='Toyota', model='Corolla', year=2020, color='Silver')
        cls.second_vehicle = Vehicle.objects.create(workshop=cls.workshop, customer=cls.second_customer, registration_number='DHAKA-5678', make='Honda', model='Civic')
        cls.other_vehicle = Vehicle.objects.create(workshop=cls.other_workshop, customer=cls.other_customer, registration_number='PRIVATE-999', make='Private Make', model='Private Model')
        cls.job = JobCard.objects.create(workshop=cls.workshop, customer=cls.customer, vehicle=cls.vehicle, complaint='Brakes make a noise.', diagnosis='Inspect the front pads.', work_description='Replace worn pads.', notes='Call before additional work.')
        cls.other_job = JobCard.objects.create(workshop=cls.other_workshop, customer=cls.other_customer, vehicle=cls.other_vehicle, complaint='Private complaint', diagnosis='Private diagnosis')


class JobModelTests(JobFixtures):
    def test_job_defaults_relationships_and_reference(self):
        self.job.full_clean()
        self.job.refresh_from_db()
        self.assertEqual(self.job.status, 'pending')
        self.assertIsNone(self.job.estimated_completion)
        self.assertIsNone(self.job.completed_at)
        self.assertEqual(self.job.reference, f'JC-{self.job.pk:06d}')
        self.assertEqual(str(self.job), self.job.reference)
        self.assertEqual(JobCard().reference, 'New job card')
        self.assertEqual(list(self.customer.job_cards.all()), [self.job])
        self.assertEqual(list(self.vehicle.job_cards.all()), [self.job])
        self.assertEqual(list(self.workshop.job_cards.all()), [self.job])

    def test_model_rejects_foreign_customer(self):
        self.job.customer = self.other_customer
        with self.assertRaises(ValidationError) as error:
            self.job.full_clean()
        self.assertIn('Select a customer belonging to this workshop.', error.exception.messages)

    def test_model_rejects_foreign_vehicle(self):
        self.job.vehicle = self.other_vehicle
        with self.assertRaises(ValidationError) as error:
            self.job.full_clean()
        self.assertIn('Select a vehicle belonging to this customer and workshop.', error.exception.messages)

    def test_model_rejects_a_different_customers_owned_vehicle(self):
        self.job.vehicle = self.second_vehicle
        with self.assertRaises(ValidationError) as error:
            self.job.full_clean()
        self.assertIn('Select a vehicle belonging to this customer and workshop.', error.exception.messages)

    def test_direct_job_writes_reject_cross_workshop_and_mismatched_vehicle_relationships(self):
        for field, value in (('customer', self.other_customer), ('vehicle', self.other_vehicle), ('vehicle', self.second_vehicle)):
            kwargs = {'workshop': self.workshop, 'customer': self.customer, 'vehicle': self.vehicle}
            kwargs[field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValidationError):
                JobCard.objects.create(complaint='Direct write', **kwargs)

        self.job.vehicle = self.second_vehicle
        with self.assertRaises(ValidationError):
            self.job.save(update_fields={'vehicle_id'})
        self.job.refresh_from_db()
        self.assertEqual(self.job.vehicle, self.vehicle)

    def test_vehicle_with_a_job_cannot_move_to_a_different_customer(self):
        self.vehicle.customer = self.second_customer
        with self.assertRaises(ValidationError):
            self.vehicle.save(update_fields={'customer'})
        self.vehicle.refresh_from_db()
        self.assertEqual(self.vehicle.customer, self.customer)

    def test_model_requires_relationships_complaint_and_valid_status(self):
        for field, value in (('workshop', None), ('customer', None), ('vehicle', None), ('complaint', ''), ('complaint', '  '), ('status', 'cancelled')):
            with self.subTest(field=field, value=value):
                job = JobCard(**{'workshop': self.workshop, 'customer': self.customer, 'vehicle': self.vehicle, 'complaint': 'Valid complaint', field: value})
                with self.assertRaises(ValidationError) as error:
                    job.full_clean()
                self.assertIn(field, error.exception.message_dict)

    def test_database_rejects_empty_complaint_and_unknown_status(self):
        for field, value in (('complaint', ''), ('status', 'invalid'), ('workshop', None), ('customer', None), ('vehicle', None)):
            with self.subTest(field=field), self.assertRaises(IntegrityError), transaction.atomic():
                JobCard.objects.create(**{'workshop': self.workshop, 'customer': self.customer, 'vehicle': self.vehicle, 'complaint': 'Valid', field: value})

    def test_job_relationships_are_protected_from_deletion(self):
        for record in (self.vehicle, self.customer, self.workshop):
            with self.assertRaises(ProtectedError):
                record.delete()
        self.assertTrue(JobCard.objects.filter(pk=self.job.pk).exists())

    def test_completion_timestamp_tracks_completion_reopening_and_recompletion(self):
        finished = self.job.created_at + timedelta(hours=2)
        with patch('django.utils.timezone.now', return_value=finished):
            self.job.status = 'completed'
            self.job.save()
        self.job.refresh_from_db()
        self.assertEqual(self.job.completed_at, finished)
        self.job.notes = 'Later note.'
        self.job.save()
        self.job.refresh_from_db()
        self.assertEqual(self.job.completed_at, finished)
        self.job.status = 'in_progress'
        self.job.save(update_fields=['status'])
        self.job.refresh_from_db()
        self.assertIsNone(self.job.completed_at)
        with patch('django.utils.timezone.now', return_value=finished + timedelta(hours=1)):
            self.job.status = 'completed'
            self.job.save(update_fields=['status'])
        self.job.refresh_from_db()
        self.assertEqual(self.job.completed_at, finished + timedelta(hours=1))

    def test_immediately_completed_job_has_a_nonnegative_duration(self):
        job = JobCard.objects.create(workshop=self.workshop, customer=self.customer, vehicle=self.vehicle, complaint='Already inspected', status='completed')
        self.assertGreaterEqual(job.completed_at, job.created_at)

    def test_partial_note_update_does_not_record_an_unsaved_status_change(self):
        self.job.status = 'completed'
        self.job.notes = 'Note only.'
        self.job.save(update_fields=['notes'])
        self.job.refresh_from_db()
        self.assertEqual(self.job.status, 'pending')
        self.assertIsNone(self.job.completed_at)

    def test_stale_status_form_preserves_newer_job_fields_and_completion_time(self):
        stale = JobCard.objects.get(pk=self.job.pk)
        original_completion = self.job.created_at + timedelta(hours=1)
        edited = {'complaint': 'New complaint', 'diagnosis': 'New diagnosis', 'work_description': 'New work', 'notes': 'New note'}
        JobCard.objects.filter(pk=self.job.pk).update(**edited)
        with patch('django.utils.timezone.now', return_value=original_completion):
            self.job.status = JobCard.Status.COMPLETED
            self.job.save(update_fields={'status'})

        form = JobStatusForm(data={'status': JobCard.Status.COMPLETED}, instance=stale)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()

        self.job.refresh_from_db()
        self.assertEqual(self.job.completed_at, original_completion)
        for field, value in edited.items():
            self.assertEqual(getattr(self.job, field), value)

    def test_reference_and_checkin_are_stable_when_job_changes(self):
        reference, checked_in = self.job.reference, self.job.created_at
        self.job.status = 'diagnosing'
        self.job.complaint = 'Updated complaint'
        self.job.save()
        self.job.refresh_from_db()
        self.assertEqual(self.job.reference, reference)
        self.assertEqual(self.job.created_at, checked_in)

    def test_turnaround_uses_only_valid_recorded_completions_in_the_workshop(self):
        start = timezone.now() - timedelta(days=1)
        JobCard.objects.filter(pk=self.job.pk).update(status='completed', created_at=start, completed_at=start + timedelta(hours=2))
        JobCard.objects.create(workshop=self.workshop, customer=self.customer, vehicle=self.vehicle, complaint='Another job', created_at=start, status='completed', completed_at=start + timedelta(hours=4))
        JobCard.objects.create(workshop=self.workshop, customer=self.customer, vehicle=self.vehicle, complaint='Untimed completed', status='completed')
        untimed = JobCard.objects.filter(workshop=self.workshop).order_by('-pk').first()
        JobCard.objects.filter(pk=untimed.pk).update(completed_at=None)
        result = job_summary(JobCard.objects.filter(workshop=self.workshop))
        self.assertEqual(result['total'], 3)
        self.assertEqual(result['completed'], 3)
        self.assertEqual(result['timed_completions'], 2)
        self.assertEqual(result['average'], timedelta(hours=3))
        self.assertEqual(result['turnaround'], '3h 0m')

    def test_no_completed_timestamps_means_no_average(self):
        self.assertIsNone(job_summary(JobCard.objects.filter(workshop=self.workshop))['turnaround'])

    def test_edit_and_status_forms_reject_inconsistent_existing_relationships(self):
        self.job.vehicle = self.second_vehicle
        for form in (JobCardEditForm(data={'complaint': 'Valid', 'status': 'pending'}, instance=self.job), JobStatusForm(data={'status': 'completed'}, instance=self.job)):
            self.assertFalse(form.is_valid())
            self.assertTrue(form.non_field_errors())


class JobPageTests(JobFixtures):
    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(self.owner)
        self.list_url = reverse('job_cards:list')
        self.add_url = reverse('job_cards:add')
        self.detail_url = reverse('job_cards:detail', args=[self.job.pk])
        self.edit_url = reverse('job_cards:edit', args=[self.job.pk])
        self.status_url = reverse('job_cards:status', args=[self.job.pk])
        self.data = {'customer': self.customer.pk, 'vehicle': self.vehicle.pk, 'complaint': 'Engine warning light.', 'status': 'pending', 'estimated_completion': '2026-12-10T16:30'}
        self.edit_data = {'complaint': 'Updated complaint.', 'diagnosis': 'Actual inspection.', 'work_description': 'Actual repairs.', 'notes': 'Additional note.', 'status': 'in_progress', 'estimated_completion': ''}

    def post(self, url, data, **headers):
        self.client.get(reverse('accounts:login'))
        return self.client.post(url, {**data, 'csrfmiddlewaretoken': self.client.cookies[settings.CSRF_COOKIE_NAME].value}, **headers)

    def snapshot(self):
        return list(JobCard.objects.order_by('pk').values()), list(Vehicle.objects.order_by('pk').values())

    def test_routes(self):
        for url, view in ((self.list_url, JobCardListView), (self.add_url, JobCardCreateView), (self.detail_url, JobCardDetailView), (self.edit_url, JobCardUpdateView), (self.status_url, JobStatusUpdateView)):
            self.assertIs(resolve(url).func.view_class, view)

    def test_list_renders_real_owned_jobs_and_links_to_details(self):
        response = self.client.get(self.list_url)
        self.assertEqual(list(response.context['jobs']), [self.job])
        for text in ('Job Card List', self.job.reference, self.customer.full_name, self.vehicle.registration_number, self.job.complaint, 'Not assigned', 'Not available yet'):
            self.assertContains(response, text)
        self.assertContains(response, f'data-job-url="{self.detail_url}"')
        self.assertContains(response, f'href="{self.detail_url}"')
        self.assertNotContains(response, self.other_job.complaint)
        self.assertNotContains(response, self.other_customer.full_name)

    def test_detail_has_both_summaries_actual_notes_and_implemented_actions(self):
        response = self.client.get(self.detail_url)
        for text in (self.job.reference, self.customer.phone, self.customer.email, self.vehicle.registration_number, '2020', self.job.complaint, self.job.diagnosis, self.job.work_description, self.job.notes, 'Not assigned', 'Not available yet', 'Update Status', 'Estimated Completion'):
            self.assertContains(response, text)
        for url in (reverse('customers:detail', args=[self.customer.pk]), reverse('vehicles:detail', args=[self.vehicle.pk]), self.edit_url, self.status_url):
            self.assertContains(response, url)
        self.assertNotContains(response, self.other_job.diagnosis)

    def test_diagnosis_and_repairs_tabs_show_their_actual_fields(self):
        for tab, text in (('diagnosis', self.job.diagnosis), ('repairs', self.job.work_description)):
            response = self.client.get(self.detail_url, {'tab': tab})
            self.assertContains(response, text)
            self.assertContains(response, self.edit_url)
            self.assertEqual(response.context['active_tab'], tab)

    def test_only_quotation_keeps_the_unavailable_state(self):
        for tab, label in (('parts', 'Parts used'), ('timeline', 'Repair timeline'), ('invoice', 'Create draft invoice')):
            response = self.client.get(self.detail_url, {'tab': tab})
            self.assertContains(response, label)
            self.assertNotContains(response, 'This section will be available when its module is implemented.')
        self.assertContains(
            self.client.get(self.detail_url, {'tab': 'quotation'}),
            'This section will be available when its module is implemented.',
        )
        self.assertEqual(self.client.get(self.detail_url, {'tab': '<script>'}).context['active_tab'], 'overview')

    def test_create_job_persists_and_assigns_workshop_on_the_server(self):
        users, workshops = User.objects.count(), Workshop.objects.count()
        response = self.post(self.add_url, {**self.data, 'workshop': self.other_workshop.pk, 'created_at': '2000-01-01', 'completed_at': '2000-01-02', 'notes': 'Forged creation notes'})
        job = JobCard.objects.get(complaint=self.data['complaint'])
        self.assertRedirects(response, reverse('job_cards:detail', args=[job.pk]), fetch_redirect_response=False)
        self.assertEqual(job.workshop, self.workshop)
        self.assertEqual(job.customer, self.customer)
        self.assertEqual(job.vehicle, self.vehicle)
        self.assertEqual(job.notes, '')
        self.assertEqual(job.created_at.year, timezone.now().year)
        self.assertIsNone(job.completed_at)
        self.assertEqual(job.estimated_completion, datetime(2026, 12, 10, 16, 30, tzinfo=dt_timezone.utc))
        self.assertEqual((User.objects.count(), Workshop.objects.count()), (users, workshops))
        self.assertContains(self.client.get(response.url), 'Job card created successfully.')

    def test_creation_allows_each_mvp_status(self):
        for status, label in JobCard.Status.choices:
            response = self.post(self.add_url, {**self.data, 'complaint': status, 'status': status})
            self.assertEqual(response.status_code, 302)
            self.assertEqual(JobCard.objects.get(complaint=status).status, status)

    def test_create_form_fields_and_customer_vehicle_choices_are_scoped(self):
        response = self.client.get(self.add_url, {'customer': self.customer.pk, 'vehicle': self.vehicle.pk})
        form = response.context['form']
        self.assertEqual(tuple(form.fields), (*self.data, 'technician'))
        self.assertEqual(list(form.fields['vehicle'].queryset), [self.vehicle])
        self.assertEqual(set(form.fields['customer'].queryset), {self.customer, self.second_customer})
        self.assertEqual(form.initial['vehicle'], self.vehicle)
        self.assertNotContains(response, self.other_vehicle.registration_number)
        self.assertNotContains(response, self.other_customer.full_name)
        self.assertContains(response, reverse('customers:add'))
        self.assertContains(response, reverse('vehicles:add'))

    def test_vehicle_list_is_empty_until_a_customer_is_selected(self):
        form = JobCardCreateForm(workshop=self.workshop)
        self.assertFalse(form.fields['vehicle'].queryset.exists())

    def test_foreign_and_mismatched_relationship_submissions_are_rejected(self):
        before = self.snapshot()
        for data in ({'customer': self.other_customer.pk, 'vehicle': self.other_vehicle.pk}, {'vehicle': self.other_vehicle.pk}, {'vehicle': self.second_vehicle.pk}, {'customer': self.second_customer.pk}, {'customer': 999999}, {'vehicle': 999999}, {'customer': 'bad'}, {'vehicle': 'bad'}, {'customer': '9' * 100}):
            with self.subTest(data=data):
                response = self.post(self.add_url, {**self.data, **data})
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.context['form'].errors)
        self.assertEqual(self.snapshot(), before)

    def test_invalid_complaint_status_and_dates_do_not_save(self):
        before = self.snapshot()
        for data in ({'complaint': ''}, {'complaint': '   '}, {'status': 'cancelled'}, {'estimated_completion': 'not-a-date'}):
            with self.subTest(data=data):
                response = self.post(self.add_url, {**self.data, **data})
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.context['form'].errors)
                self.assertContains(response, 'Please correct the errors below.')
        self.assertEqual(self.snapshot(), before)

    def test_foreign_and_mismatched_query_preselections_return_404(self):
        for data in ({'customer': self.other_customer.pk}, {'customer': self.customer.pk, 'vehicle': self.other_vehicle.pk}, {'customer': self.customer.pk, 'vehicle': self.second_vehicle.pk}, {'customer': 'bad'}, {'vehicle': self.vehicle.pk}, {'customer': '9' * 100}):
            self.assertEqual(self.client.get(self.add_url, data).status_code, 404)

    def test_edit_persists_notes_and_keeps_all_relationships_fixed(self):
        checked_in, reference = self.job.created_at, self.job.reference
        response = self.post(self.edit_url, {**self.edit_data, 'workshop': self.other_workshop.pk, 'customer': self.other_customer.pk, 'vehicle': self.other_vehicle.pk, 'created_at': '2000-01-01'})
        self.assertRedirects(response, self.detail_url, fetch_redirect_response=False)
        self.job.refresh_from_db()
        for field, value in self.edit_data.items():
            self.assertEqual(getattr(self.job, field), value if field != 'estimated_completion' else None)
        self.assertEqual((self.job.workshop, self.job.customer, self.job.vehicle), (self.workshop, self.customer, self.vehicle))
        self.assertEqual(self.job.created_at, checked_in)
        self.assertEqual(self.job.reference, reference)
        self.assertContains(self.client.get(self.detail_url), 'Job card updated successfully.')

    def test_edit_form_omits_relationships_and_shows_existing_fields(self):
        response = self.client.get(self.edit_url)
        self.assertEqual(tuple(field.name for field in JobCardEditForm().visible_fields()), (*self.edit_data, 'technician'))
        self.assertEqual(response.context['form'].initial['complaint'], self.job.complaint)
        self.assertContains(response, 'type="hidden" name="original_status" value="pending"')
        for field in ('workshop', 'customer', 'vehicle', 'created_at', 'updated_at', 'completed_at'):
            self.assertNotContains(response, f'name="{field}"')

    def test_invalid_edit_does_not_modify_the_job(self):
        before = self.snapshot()
        response = self.post(self.edit_url, {**self.edit_data, 'status': 'invalid'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.snapshot(), before)

    def test_status_update_persists_completion_and_preserves_other_fields(self):
        response = self.post(self.status_url, {'status': 'completed', 'complaint': 'Forged', 'customer': self.other_customer.pk, 'vehicle': self.other_vehicle.pk, 'workshop': self.other_workshop.pk})
        self.assertRedirects(response, self.detail_url, fetch_redirect_response=False)
        self.job.refresh_from_db()
        self.assertEqual(self.job.status, 'completed')
        self.assertIsNotNone(self.job.completed_at)
        self.assertEqual(self.job.complaint, 'Brakes make a noise.')
        self.assertEqual(self.job.customer, self.customer)
        self.assertEqual(tuple(JobStatusForm().fields), ('status',))
        self.assertContains(self.client.get(self.detail_url), 'Job status updated successfully.')

    def test_status_update_can_reopen_a_completed_job(self):
        self.post(self.status_url, {'status': 'completed'})
        self.post(self.status_url, {'status': 'diagnosing'})
        self.job.refresh_from_db()
        self.assertEqual(self.job.status, 'diagnosing')
        self.assertIsNone(self.job.completed_at)

    def test_edit_from_an_older_page_keeps_a_status_the_editor_did_not_change(self):
        form = self.client.get(self.edit_url).context['form']
        data = {**form.initial, 'estimated_completion': '', 'notes': 'Edited while status changed.'}
        self.post(self.status_url, {'status': JobCard.Status.COMPLETED})
        self.job.refresh_from_db()
        completed_at = self.job.completed_at

        self.assertRedirects(self.post(self.edit_url, data), self.detail_url)
        self.job.refresh_from_db()
        self.assertEqual(self.job.status, JobCard.Status.COMPLETED)
        self.assertEqual(self.job.completed_at, completed_at)
        self.assertEqual(self.job.notes, data['notes'])

        data['status'] = JobCard.Status.DIAGNOSING
        self.assertRedirects(self.post(self.edit_url, data), self.detail_url)
        self.job.refresh_from_db()
        self.assertEqual(self.job.status, JobCard.Status.DIAGNOSING)
        self.assertIsNone(self.job.completed_at)

    def test_invalid_status_update_renders_an_error_and_changes_nothing(self):
        before = self.snapshot()
        response = self.post(self.status_url, {'status': 'invalid'})
        self.assertContains(response, 'Select a valid job status.', status_code=400)
        self.assertTrue(response.context['status_form'].errors)
        self.assertEqual(self.snapshot(), before)

    def test_search_matches_reference_number_customer_registration_make_and_model(self):
        for query in (self.job.reference, str(self.job.pk), 'Maya', 'DHAKA-1234', 'Toyota', 'Corolla'):
            response = self.client.get(self.list_url, {'q': query, 'workshop': self.other_workshop.pk})
            self.assertEqual(list(response.context['jobs']), [self.job])
        for query in ('Private', self.other_job.reference, '9' * 255):
            self.assertEqual(list(self.client.get(self.list_url, {'q': query}).context['jobs']), [])

    def test_status_filters_use_the_four_mvp_statuses(self):
        for status, label in JobCard.Status.choices:
            self.job.status = status
            self.job.save()
            self.assertEqual(list(self.client.get(self.list_url, {'status': status}).context['jobs']), [self.job])
        self.assertEqual(list(self.client.get(self.list_url, {'status': 'pending'}).context['jobs']), [])

    def test_checkin_date_filter_is_inclusive(self):
        checked_in = datetime(2026, 11, 20, 23, 59, tzinfo=dt_timezone.utc)
        JobCard.objects.filter(pk=self.job.pk).update(created_at=checked_in)
        self.assertEqual(list(self.client.get(self.list_url, {'date_from': '2026-11-20', 'date_to': '2026-11-20'}).context['jobs']), [self.job])
        for parameters in ({'date_from': '2026-11-21'}, {'date_to': '2026-11-19'}):
            self.assertEqual(list(self.client.get(self.list_url, parameters).context['jobs']), [])

    def test_invalid_filters_are_reported_without_data_or_database_errors(self):
        for data in ({'date_from': 'bad'}, {'date_from': '2026-12-20', 'date_to': '2026-12-01'}, {'status': 'invalid'}, {'q': 'x' * 256}, {'sort': 'customer__workshop'}):
            response = self.client.get(self.list_url, data)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context['filter_form'].errors)
            self.assertEqual(list(response.context['jobs']), [])

    def test_checkin_sorting_keeps_search_and_workshop_isolation(self):
        older = JobCard.objects.create(workshop=self.workshop, customer=self.customer, vehicle=self.vehicle, complaint='Older job', created_at=self.job.created_at - timedelta(days=1))
        for sort, expected in (('newest', [self.job, older]), ('oldest', [older, self.job])):
            response = self.client.get(self.list_url, {'q': 'Toyota', 'status': 'pending', 'sort': sort})
            self.assertEqual(list(response.context['jobs']), expected)
            self.assertNotContains(response, self.other_job.complaint)
            self.assertContains(response, 'name="q" value="Toyota"')

    def test_pagination_has_ten_jobs_and_preserves_all_filters(self):
        JobCard.objects.bulk_create([JobCard(workshop=self.workshop, customer=self.customer, vehicle=self.vehicle, complaint=f'Paged {index}') for index in range(20)])
        params = {'q': 'Toyota', 'status': 'pending', 'date_from': timezone.now().date().isoformat(), 'date_to': timezone.now().date().isoformat()}
        first = self.client.get(self.list_url, params)
        second = self.client.get(self.list_url, {**params, 'page': 2})
        self.assertEqual(first.context['paginator'].count, 21)
        self.assertEqual(len(first.context['jobs']), 10)
        self.assertEqual(len(second.context['jobs']), 10)
        self.assertContains(first, 'page=2')
        for key, value in params.items():
            self.assertContains(first, urlencode({key: value}))

    def test_summary_is_scoped_and_independent_of_search(self):
        response = self.client.get(self.list_url, {'q': 'Missing'})
        self.assertEqual(response.context['summary']['total'], 1)
        self.assertEqual(response.context['summary']['pending'], 1)
        self.assertEqual(response.context['summary']['completed'], 0)
        self.assertEqual(list(response.context['jobs']), [])

    def test_empty_states_have_no_fabricated_records_or_trends(self):
        empty_owner = User.objects.create_user(username='empty-jobs-owner', role=User.Role.WORKSHOP_ADMIN)
        Workshop.objects.create(owner=empty_owner, name='Empty Jobs Workshop')
        self.client.force_login(empty_owner)
        response = self.client.get(self.list_url)
        self.assertContains(response, 'No job cards yet')
        self.assertContains(response, 'Not available yet')
        self.assertEqual(response.context['summary']['total'], 0)
        self.assertIsNone(response.context['summary']['average'])
        self.assertContains(response, 'disabled title="CSV export is not available yet"')

    def test_cross_workshop_detail_edit_and_status_access_return_404(self):
        before = self.snapshot()
        for name in ('detail', 'edit'):
            self.assertEqual(self.client.get(reverse(f'job_cards:{name}', args=[self.other_job.pk])).status_code, 404)
        self.assertEqual(self.post(reverse('job_cards:edit', args=[self.other_job.pk]), self.edit_data).status_code, 404)
        self.assertEqual(self.post(reverse('job_cards:status', args=[self.other_job.pk]), {'status': 'completed'}).status_code, 404)
        self.assertEqual(self.snapshot(), before)

    def test_each_admin_sees_only_their_workshop(self):
        self.client.force_login(self.other_owner)
        self.assertEqual(list(self.client.get(self.list_url).context['jobs']), [self.other_job])
        self.assertEqual(self.client.get(self.detail_url).status_code, 404)

    def test_inconsistent_external_records_cannot_leak_related_customer_data(self):
        JobCard.objects.filter(pk=self.job.pk).update(customer=self.other_customer)
        response = self.client.get(self.list_url)
        self.assertEqual(list(response.context['jobs']), [])
        self.assertNotContains(response, self.other_customer.full_name)
        self.assertEqual(self.client.get(self.detail_url).status_code, 404)
        self.assertEqual(self.post(self.status_url, {'status': 'completed'}).status_code, 404)

    def test_customers_reserved_unknown_and_privileged_wrong_roles_get_403(self):
        before = self.snapshot()
        for role in (*[value for value, label in User.Role.choices if value != 'workshop_admin'], 'unknown'):
            User.objects.filter(pk=self.owner.pk).update(role=role, is_staff=True, is_superuser=True)
            for url in (self.list_url, self.add_url, self.detail_url, self.edit_url):
                self.assertEqual(self.client.get(url).status_code, 403)
            for url, data in ((self.add_url, self.data), (self.edit_url, self.edit_data), (self.status_url, {'status': 'completed'})):
                self.assertEqual(self.post(url, data).status_code, 403)
        self.assertEqual(self.snapshot(), before)

    def test_anonymous_users_redirect_to_login_for_every_route(self):
        self.client.logout()
        for url in (self.list_url, self.add_url, self.detail_url, self.edit_url, self.status_url):
            self.assertRedirects(self.client.get(url), f'{reverse("accounts:login")}?next={url}', fetch_redirect_response=False)
        for url, data in ((self.add_url, self.data), (self.edit_url, self.edit_data), (self.status_url, {'status': 'completed'})):
            self.assertRedirects(self.post(url, data), f'{reverse("accounts:login")}?next={url}', fetch_redirect_response=False)

    def test_missing_workshop_is_safe_and_cannot_create_records(self):
        owner = User.objects.create_user(username='job-unconfigured', role='workshop_admin')
        self.client.force_login(owner)
        before = self.snapshot()
        for url in (self.list_url, self.add_url):
            self.assertContains(self.client.get(url), 'Workshop not configured')
        self.assertContains(self.post(self.add_url, self.data), 'Workshop not configured')
        for url in (self.detail_url, self.edit_url):
            self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.post(self.status_url, {'status': 'completed'}).status_code, 404)
        self.assertEqual(self.snapshot(), before)

    def test_get_requests_are_read_only_and_status_is_post_only(self):
        before = self.snapshot()
        for url in (self.list_url, self.add_url, self.detail_url, self.edit_url):
            self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.client.get(self.status_url, {'status': 'completed'}).status_code, 405)
        self.assertEqual(self.snapshot(), before)

    def test_csrf_is_required_for_create_edit_and_status_updates(self):
        before = self.snapshot()
        for url, data in ((self.add_url, self.data), (self.edit_url, self.edit_data), (self.status_url, {'status': 'completed'})):
            self.assertEqual(self.client.post(url, data).status_code, 403)
            self.assertEqual(self.client.post(url, {**data, 'csrfmiddlewaretoken': 'invalid'}).status_code, 403)
            self.assertEqual(self.post(url, data, HTTP_ORIGIN='https://untrusted.example').status_code, 403)
        self.assertEqual(self.snapshot(), before)

    def test_no_delete_or_unimplemented_mutation_routes_exist(self):
        self.assertEqual(self.client.get(self.detail_url + 'delete/').status_code, 404)
        for url in (self.list_url, self.detail_url):
            self.assertEqual(self.post(url, self.data).status_code, 405)

    def test_rendered_content_and_vehicle_json_are_escaped(self):
        self.job.complaint = '<script>alert(1)</script>'
        self.job.notes = '<img src=x onerror=alert(1)>'
        self.job.save()
        self.vehicle.registration_number = '</script><script>alert(2)</script>'
        self.vehicle.save()
        for url in (self.list_url, self.detail_url, self.add_url):
            response = self.client.get(url)
            self.assertNotContains(response, '<script>alert(')
        self.assertContains(self.client.get(self.detail_url), '&lt;script&gt;')
        self.assertContains(self.client.get(self.add_url), '\\u003C/script\\u003E')

    def test_shared_layout_navigation_and_private_cache_headers_are_preserved(self):
        for url in (self.list_url, self.detail_url, self.add_url, self.edit_url):
            response = self.client.get(url)
            for template in ('base.html', 'components/sidebar.html', 'components/navbar.html'):
                self.assertTemplateUsed(response, template)
            self.assertContains(response, f'href="{self.list_url}" aria-current="page"')
            self.assertIn('no-store', response['Cache-Control'])

    def test_staff_and_superuser_flags_are_never_granted(self):
        self.post(self.add_url, self.data)
        self.post(self.edit_url, self.edit_data)
        self.post(self.status_url, {'status': 'completed'})
        self.owner.refresh_from_db()
        self.assertFalse(self.owner.is_staff)
        self.assertFalse(self.owner.is_superuser)
