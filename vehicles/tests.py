from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models.deletion import ProtectedError
from django.test import Client, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from customers.models import WorkshopCustomer
from job_cards.models import JobCard
from workshops.models import Workshop

from .forms import VehicleForm
from .models import Vehicle

User = get_user_model()


class VehicleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username='vehicle-owner', role='workshop_admin')
        cls.other_owner = User.objects.create_user(username='vehicle-other', role='workshop_admin')
        cls.workshop = Workshop.objects.create(owner=cls.owner, name='Workshop A')
        cls.other_workshop = Workshop.objects.create(owner=cls.other_owner, name='Workshop B')
        cls.customer = WorkshopCustomer.objects.create(workshop=cls.workshop, full_name='Vehicle Customer', phone='01712345678')
        cls.other_customer = WorkshopCustomer.objects.create(workshop=cls.other_workshop, full_name='Private Customer', phone='01712345679')
        cls.vehicle = Vehicle.objects.create(workshop=cls.workshop, customer=cls.customer, registration_number='DHAKA-1234', make='Toyota', model='Corolla')
        cls.other_vehicle = Vehicle.objects.create(workshop=cls.other_workshop, customer=cls.other_customer, registration_number='PRIVATE', make='Private', model='Vehicle')

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(self.owner)
        self.add_url = reverse('vehicles:add')
        self.detail_url = reverse('vehicles:detail', args=[self.vehicle.pk])
        self.edit_url = reverse('vehicles:edit', args=[self.vehicle.pk])
        self.list_url = reverse('vehicles:list')
        self.data = {'customer': self.customer.pk, 'registration_number': 'DHAKA-5678', 'make': 'Honda', 'model': 'Civic', 'year': '2022', 'color': 'Silver'}

    def post_vehicle(self, **data):
        return self.post_form(self.add_url, {**self.data, **data})

    def post_form(self, url, data):
        self.client.get(reverse('accounts:login'))
        return self.client.post(url, {**data, 'csrfmiddlewaretoken': self.client.cookies[settings.CSRF_COOKIE_NAME].value})

    def create_job(self, **overrides):
        return JobCard.objects.create(**{
            'workshop': self.workshop, 'customer': self.customer, 'vehicle': self.vehicle,
            'complaint': 'Fictional inspection', **overrides,
        })

    def test_defaults_relationships_and_readable_name(self):
        self.vehicle.full_clean()
        self.assertIsNone(self.vehicle.year)
        self.assertEqual(self.vehicle.color, '')
        self.assertEqual(list(self.customer.vehicles.all()), [self.vehicle])
        self.assertEqual(list(self.workshop.vehicles.all()), [self.vehicle])
        self.assertIn('DHAKA-1234', str(self.vehicle))
        self.assertIsNotNone(self.vehicle.created_at)

    def test_model_rejects_a_customer_from_another_workshop(self):
        self.vehicle.customer = self.other_customer
        with self.assertRaises(ValidationError) as error:
            self.vehicle.full_clean()
        self.assertIn('customer', error.exception.message_dict)

    def test_direct_vehicle_writes_reject_cross_workshop_relationships(self):
        with self.assertRaises(ValidationError):
            Vehicle.objects.create(workshop=self.workshop, customer=self.other_customer, registration_number='NEW', make='Honda', model='Civic')

        self.vehicle.workshop = self.other_workshop
        self.vehicle.customer = self.other_customer
        # Only the submitted customer would be saved, so the stored workshop still applies.
        with self.assertRaises(ValidationError):
            self.vehicle.save(update_fields={'customer_id'})
        self.vehicle.refresh_from_db()
        self.assertEqual(self.vehicle.customer, self.customer)

    def test_customer_with_a_vehicle_cannot_move_to_another_workshop(self):
        self.customer.workshop = self.other_workshop
        with self.assertRaises(ValidationError):
            self.customer.save(update_fields={'workshop'})
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.workshop, self.workshop)

    def test_model_rejects_invalid_required_fields_and_year(self):
        for field, value in (('registration_number', ''), ('registration_number', '  '), ('make', ' '), ('model', ''), ('year', 0), ('year', -1), ('year', 10000)):
            with self.subTest(field=field, value=value):
                vehicle = Vehicle(workshop=self.workshop, customer=self.customer, **{**{key: val for key, val in self.data.items() if key != 'customer'}, field: value})
                with self.assertRaises(ValidationError):
                    vehicle.full_clean()

    def test_database_required_fields_and_year_constraints(self):
        for field, value in (('registration_number', ''), ('make', ''), ('model', ''), ('year', 0), ('year', 10000), ('workshop', None), ('customer', None)):
            with self.subTest(field=field, value=value), self.assertRaises(IntegrityError), transaction.atomic():
                Vehicle.objects.create(**{'workshop': self.workshop, 'customer': self.customer, 'registration_number': 'NEW', 'make': 'Honda', 'model': 'Civic', field: value})

    def test_vehicle_protects_customer_and_workshop_from_deletion(self):
        for record in (self.customer, self.workshop):
            with self.assertRaises(ProtectedError):
                record.delete()
        self.assertTrue(Vehicle.objects.filter(pk=self.vehicle.pk).exists())

    def test_register_vehicle_persists_and_preselects_it_for_a_job(self):
        response = self.post_vehicle(created_at='2000-01-01')
        vehicle = Vehicle.objects.get(registration_number='DHAKA-5678')
        self.assertRedirects(response, reverse('job_cards:add') + f'?customer={self.customer.pk}&vehicle={vehicle.pk}', fetch_redirect_response=False)
        self.assertEqual(vehicle.workshop, self.workshop)
        self.assertEqual(vehicle.customer, self.customer)
        self.assertEqual(vehicle.year, 2022)
        self.assertContains(self.client.get(response.url), 'Vehicle registered successfully.')
        self.owner.refresh_from_db()
        self.assertFalse(self.owner.is_staff)
        self.assertFalse(self.owner.is_superuser)

    def test_registration_form_has_only_scoped_customers(self):
        response = self.client.get(self.add_url, {'customer': self.customer.pk})
        self.assertEqual(response.context['form'].initial['customer'], self.customer)
        self.assertEqual(list(response.context['form'].fields['customer'].queryset), [self.customer])
        self.assertEqual(tuple(VehicleForm(workshop=self.workshop).fields), tuple(self.data))
        self.assertNotContains(response, self.other_customer.full_name)
        self.assertNotContains(response, 'name="workshop"')

    def test_invalid_registration_and_foreign_customer_are_rejected(self):
        for data in ({'customer': self.other_customer.pk}, {'customer': 999999}, {'registration_number': ' '}, {'year': -1}, {'year': 'not-a-year'}):
            with self.subTest(data=data):
                response = self.post_vehicle(**data)
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.context['form'].errors)
        self.assertEqual(Vehicle.objects.count(), 2)

    def test_vehicle_detail_renders_real_owned_data(self):
        response = self.client.get(self.detail_url)
        for text in ('DHAKA-1234', 'Toyota', 'Corolla', self.customer.full_name, 'Create Job Card'):
            self.assertContains(response, text)
        self.assertNotContains(response, self.other_vehicle.registration_number)

    def test_foreign_vehicle_and_customer_preselection_return_404(self):
        for url, params in ((reverse('vehicles:detail', args=[self.other_vehicle.pk]), {}), (self.add_url, {'customer': self.other_customer.pk}), (self.add_url, {'customer': 'bad'}), (self.add_url, {'customer': '9' * 100})):
            self.assertEqual(self.client.get(url, params).status_code, 404)

    def test_vehicle_pages_require_the_administrator_role(self):
        for role in (*[value for value, label in User.Role.choices if value != 'workshop_admin'], 'unknown'):
            # Simulate an external role change that bypasses ordinary save validation.
            User.objects.filter(pk=self.owner.pk).update(role=role)
            for url in (self.list_url, self.add_url, self.detail_url, self.edit_url):
                self.assertEqual(self.client.get(url).status_code, 403)
            self.assertEqual(self.post_vehicle().status_code, 403)
            self.assertEqual(self.post_form(self.edit_url, {'registration_number': 'Forbidden'}).status_code, 403)
        self.assertEqual(Vehicle.objects.count(), 2)

    def test_vehicle_pages_redirect_anonymous_users(self):
        self.client.logout()
        for url in (self.list_url, self.add_url, self.detail_url, self.edit_url):
            self.assertRedirects(self.client.get(url), f'{reverse("accounts:login")}?next={url}', fetch_redirect_response=False)

    def test_vehicle_registration_requires_csrf(self):
        self.assertEqual(self.client.post(self.add_url, self.data).status_code, 403)
        self.assertEqual(Vehicle.objects.count(), 2)

    def test_missing_workshop_never_creates_a_vehicle(self):
        owner = User.objects.create_user(username='vehicle-no-workshop', role='workshop_admin')
        self.client.force_login(owner)
        self.assertContains(self.client.get(self.add_url), 'Workshop not configured')
        self.assertContains(self.client.get(self.list_url), 'Workshop not configured')
        self.assertContains(self.post_vehicle(), 'Workshop not configured')
        self.assertEqual(self.client.get(self.detail_url).status_code, 404)
        self.assertEqual(self.client.get(self.edit_url).status_code, 404)
        self.assertEqual(Vehicle.objects.count(), 2)

    def test_vehicle_get_requests_are_read_only_and_no_delete_route_exists(self):
        before = list(Vehicle.objects.values())
        self.client.get(self.add_url, self.data)
        self.client.get(self.detail_url)
        self.client.get(self.list_url)
        self.assertEqual(self.client.get(self.edit_url).status_code, 200)
        self.assertEqual(list(Vehicle.objects.values()), before)
        self.assertEqual(self.client.get(self.detail_url + 'delete/').status_code, 404)

    def test_inconsistent_external_vehicle_cannot_expose_another_workshops_customer(self):
        Vehicle.objects.filter(pk=self.vehicle.pk).update(customer=self.other_customer)
        self.assertEqual(self.client.get(self.detail_url).status_code, 404)
        self.assertEqual(self.client.get(self.edit_url).status_code, 404)
        self.assertNotContains(self.client.get(self.list_url), self.vehicle.registration_number)

    def test_directory_shows_owned_vehicles_and_most_recent_active_status(self):
        self.create_job(status=JobCard.Status.PENDING)
        latest_active = self.create_job(status=JobCard.Status.IN_PROGRESS)
        self.create_job(status=JobCard.Status.COMPLETED)
        inconsistent = self.create_job(status=JobCard.Status.DIAGNOSING)
        JobCard.objects.filter(pk=inconsistent.pk).update(customer=self.other_customer)

        response = self.client.get(self.list_url)
        self.assertEqual(response.context['total_vehicles'], 1)
        self.assertEqual(list(response.context['vehicles']), [self.vehicle])
        self.assertEqual(response.context['vehicles'][0].active_job_status, latest_active.status)
        for label in ('DHAKA-1234', 'Toyota Corolla', self.customer.full_name, 'In Progress', 'Add Vehicle'):
            self.assertContains(response, label)
        for url in (self.detail_url, self.edit_url):
            self.assertContains(response, f'href="{url}"')
        self.assertNotContains(response, self.other_vehicle.registration_number)
        self.assertNotContains(response, self.other_customer.full_name)

    def test_directory_searches_registration_make_model_and_customer_name(self):
        for query in ('haka-123', 'TOYOTA', 'rolla', 'vehicle customer'):
            with self.subTest(query=query):
                response = self.client.get(self.list_url, {'q': query})
                self.assertEqual(list(response.context['vehicles']), [self.vehicle])
        response = self.client.get(self.list_url, {'q': self.other_customer.full_name})
        self.assertContains(response, 'No vehicles match these filters.')
        self.assertEqual(response.context['total_vehicles'], 1)

    def test_directory_filter_options_and_search_results_are_scoped(self):
        Vehicle.objects.filter(pk=self.vehicle.pk).update(year=2022, color='Blue')
        Vehicle.objects.filter(pk=self.other_vehicle.pk).update(year=1980)
        response = self.client.get(self.list_url, {'q': 'DHAKA', 'make': 'Toyota', 'year': 2022})
        self.assertEqual(list(response.context['vehicles']), [self.vehicle])
        self.assertContains(response, 'Blue')
        self.assertNotContains(response, '1980')
        self.assertNotContains(response, 'Private')
        for filters in ({'q': 'other', 'make': 'Toyota', 'year': 2022}, {'make': 'Honda'}, {'year': 1980}):
            with self.subTest(filters=filters):
                self.assertContains(self.client.get(self.list_url, filters), 'No vehicles match these filters.')
        self.assertContains(self.client.get(self.list_url, {'year': 'invalid'}), 'Correct the filters to search again.')

    def test_directory_distinguishes_empty_workshop_from_no_search_match(self):
        Vehicle.objects.filter(workshop=self.workshop).delete()
        response = self.client.get(self.list_url)
        self.assertEqual(response.context['total_vehicles'], 0)
        self.assertContains(response, 'No vehicles registered yet.')
        self.assertNotContains(response, 'No vehicles match these filters.')

    def test_directory_pagination_preserves_filters_without_per_row_queries(self):
        filters = {'q': 'Vehicle Customer', 'make': 'Toyota', 'year': 2022}
        Vehicle.objects.filter(pk=self.vehicle.pk).update(year=2022)
        with CaptureQueriesContext(connection) as initial:
            self.client.get(self.list_url, filters)
        Vehicle.objects.bulk_create([
            Vehicle(workshop=self.workshop, customer=self.customer, registration_number=f'TEST-{index:02}', make='Toyota', model='Corolla', year=2022)
            for index in range(21)
        ])
        with CaptureQueriesContext(connection) as populated:
            response = self.client.get(self.list_url, filters)
        self.assertEqual(len(populated), len(initial))
        self.assertEqual(len(response.context['vehicles']), 20)
        self.assertContains(response, 'q=Vehicle+Customer&amp;make=Toyota&amp;year=2022&amp;page=2')
        second = self.client.get(self.list_url, {**filters, 'page': 2})
        self.assertEqual([vehicle.registration_number for vehicle in second.context['vehicles']], ['TEST-19', 'TEST-20'])

    def test_directory_registration_redirects_to_detail_with_no_unique_registration_rule(self):
        url = reverse('vehicles:add', query={'source': 'directory', 'next': 'https://example.invalid'})
        self.assertContains(self.client.get(url), f'action="{self.add_url}?source=directory"')
        response = self.post_form(url, {**self.data, 'registration_number': self.vehicle.registration_number})
        vehicle = Vehicle.objects.latest('pk')
        self.assertEqual(vehicle.registration_number, self.vehicle.registration_number)
        self.assertRedirects(response, reverse('vehicles:detail', args=[vehicle.pk]))

    def test_invalid_registration_source_is_rejected_on_get_and_post(self):
        url = reverse('vehicles:add', query={'source': 'https://example.invalid'})
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.post_form(url, self.data).status_code, 404)
        self.assertEqual(Vehicle.objects.count(), 2)

    def test_customer_profile_registration_stays_attached_to_that_customer(self):
        profile_url = reverse('customers:detail', args=[self.customer.pk])
        url = reverse('vehicles:add', query={'source': 'customer', 'customer': self.customer.pk})
        response = self.client.get(url)
        self.assertTrue(response.context['form'].fields['customer'].disabled)
        self.assertContains(response, f'href="{profile_url}"')
        another_customer = WorkshopCustomer.objects.create(workshop=self.workshop, full_name='Another Customer', phone='01712345680')
        self.assertContains(self.post_form(url, {**self.data, 'customer': another_customer.pk}), 'Select the customer from this profile.')
        self.assertEqual(Vehicle.objects.count(), 2)
        response = self.post_form(url, {field: value for field, value in self.data.items() if field != 'customer'})
        vehicle = Vehicle.objects.get(registration_number='DHAKA-5678')
        self.assertEqual(vehicle.customer, self.customer)
        self.assertRedirects(response, reverse('vehicles:detail', args=[vehicle.pk]))
        self.assertIsNone(vehicle.customer.account_id)
        foreign_source = reverse('vehicles:add', query={'source': 'customer', 'customer': self.other_customer.pk})
        self.assertEqual(self.post_form(foreign_source, self.data).status_code, 404)
        self.assertEqual(self.client.get(self.add_url, {'source': 'customer'}).status_code, 404)

    def test_registration_rejects_forged_relationship_fields(self):
        for field in ('workshop', 'workshop_id', 'customer_id', 'owner', 'owner_id', 'account', 'account_id'):
            with self.subTest(field=field):
                self.assertContains(self.post_vehicle(**{field: self.other_customer.pk}), 'Ownership fields cannot be submitted.')
        self.assertEqual(Vehicle.objects.count(), 2)

    def test_edit_persists_only_vehicle_attributes_and_keeps_existing_job_records(self):
        job = self.create_job()
        data = {field: value for field, value in self.data.items() if field != 'customer'}
        response = self.client.get(self.edit_url)
        self.assertEqual(set(response.context['form'].fields), set(data))
        self.assertRedirects(self.post_form(self.edit_url, data), self.detail_url)
        self.vehicle.refresh_from_db()
        job.refresh_from_db()
        for field, value in {**data, 'year': 2022}.items():
            self.assertEqual(getattr(self.vehicle, field), value)
        self.assertEqual((self.vehicle.workshop, self.vehicle.customer), (self.workshop, self.customer))
        self.assertEqual((job.workshop, job.customer, job.vehicle), (self.workshop, self.customer, self.vehicle))
        self.assertRedirects(self.post_form(self.edit_url, {**data, 'year': '', 'color': ''}), self.detail_url)
        self.vehicle.refresh_from_db()
        self.assertIsNone(self.vehicle.year)
        self.assertEqual(self.vehicle.color, '')

    def test_edit_rejects_invalid_forged_foreign_and_csrf_free_writes(self):
        data = {field: value for field, value in self.data.items() if field != 'customer'}
        foreign_url = reverse('vehicles:edit', args=[self.other_vehicle.pk])
        before = list(Vehicle.objects.values())
        self.assertEqual(self.client.get(foreign_url).status_code, 404)
        self.assertEqual(self.client.post(self.edit_url, data).status_code, 403)
        self.assertEqual(self.post_form(foreign_url, data).status_code, 404)
        for field in ('customer', 'customer_id', 'workshop', 'workshop_id', 'owner', 'account'):
            with self.subTest(field=field):
                self.assertContains(self.post_form(self.edit_url, {**data, field: self.other_customer.pk}), 'Ownership fields cannot be submitted.')
        self.assertTrue(self.post_form(self.edit_url, {**data, 'year': '10000'}).context['form'].errors)
        self.assertEqual(list(Vehicle.objects.values()), before)

    def test_detail_and_customer_profile_show_scoped_active_and_completed_records(self):
        now = timezone.now()
        active = self.create_job(status=JobCard.Status.DIAGNOSING, estimated_completion=now)
        completed = self.create_job(status=JobCard.Status.COMPLETED, complaint='Completed brake inspection')
        legacy = self.create_job(status=JobCard.Status.COMPLETED, complaint='Legacy inspection')
        JobCard.objects.filter(pk=legacy.pk).update(completed_at=None)
        inconsistent = self.create_job(complaint='Inconsistent job')
        JobCard.objects.filter(pk=inconsistent.pk).update(vehicle=self.other_vehicle)
        self.create_job(workshop=self.other_workshop, customer=self.other_customer, vehicle=self.other_vehicle, complaint='Foreign job')
        profile_url = reverse('customers:detail', args=[self.customer.pk])

        vehicle_response = self.client.get(self.detail_url)
        profile_response = self.client.get(profile_url)
        self.assertEqual(list(vehicle_response.context['active_jobs']), [active])
        self.assertEqual(list(vehicle_response.context['service_history']), [completed, legacy])
        self.assertEqual(list(profile_response.context['open_jobs']), [active])
        self.assertEqual(list(profile_response.context['recent_service']), [completed, legacy])
        self.assertEqual(list(profile_response.context['vehicles']), [self.vehicle])
        for response in (vehicle_response, profile_response):
            for job in (active, completed, legacy):
                self.assertContains(response, f'href="{reverse("job_cards:detail", args=[job.pk])}"')
            self.assertContains(response, 'Not recorded')
            self.assertContains(response, 'Diagnosing')
            self.assertNotContains(response, 'Inconsistent job')
            self.assertNotContains(response, 'Foreign job')
        self.assertContains(vehicle_response, f'href="{profile_url}"')
        self.assertContains(vehicle_response, f'customer={self.customer.pk}&amp;vehicle={self.vehicle.pk}')
        self.assertContains(profile_response, f'href="{self.detail_url}"')

    def test_detail_paginates_each_job_history_independently(self):
        for index in range(11):
            self.create_job(complaint=f'Open work {index}')
            self.create_job(complaint=f'Past work {index}', status=JobCard.Status.COMPLETED)
        response = self.client.get(self.detail_url, {'active_page': 2})
        self.assertEqual([job.complaint for job in response.context['active_jobs']], ['Open work 0'])
        self.assertEqual(len(response.context['service_history']), 10)
        self.assertContains(response, 'active_page=2&amp;history_page=2#vehicle-service-history')
        response = self.client.get(self.detail_url, {'history_page': 2})
        self.assertEqual([job.complaint for job in response.context['service_history']], ['Past work 0'])
        self.assertEqual(len(response.context['active_jobs']), 10)

    def test_vehicle_navigation_leaves_job_card_intake_active_for_existing_callers(self):
        job_list = reverse('job_cards:list')
        for url in (self.list_url, self.detail_url, self.edit_url, self.add_url + '?source=directory'):
            response = self.client.get(url)
            self.assertContains(response, f'href="{self.list_url}" aria-current="page"')
            self.assertNotContains(response, f'href="{job_list}" aria-current="page"')
        for url in (job_list, self.add_url + f'?customer={self.customer.pk}'):
            response = self.client.get(url)
            self.assertContains(response, f'href="{job_list}" aria-current="page"')
            self.assertNotContains(response, f'href="{self.list_url}" aria-current="page"')
