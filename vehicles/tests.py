from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.test import Client, TestCase
from django.urls import reverse

from customers.models import WorkshopCustomer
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
        self.data = {'customer': self.customer.pk, 'registration_number': 'DHAKA-5678', 'make': 'Honda', 'model': 'Civic', 'year': '2022', 'color': 'Silver'}

    def post_vehicle(self, **data):
        self.client.get(reverse('accounts:login'))
        return self.client.post(self.add_url, {**self.data, 'csrfmiddlewaretoken': self.client.cookies[settings.CSRF_COOKIE_NAME].value, **data})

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
        response = self.post_vehicle(workshop=self.other_workshop.pk, owner=self.other_owner.pk, created_at='2000-01-01')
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
            for url in (self.add_url, self.detail_url):
                self.assertEqual(self.client.get(url).status_code, 403)
            self.assertEqual(self.post_vehicle().status_code, 403)
        self.assertEqual(Vehicle.objects.count(), 2)

    def test_vehicle_pages_redirect_anonymous_users(self):
        self.client.logout()
        for url in (self.add_url, self.detail_url):
            self.assertRedirects(self.client.get(url), f'{reverse("accounts:login")}?next={url}', fetch_redirect_response=False)

    def test_vehicle_registration_requires_csrf(self):
        self.assertEqual(self.client.post(self.add_url, self.data).status_code, 403)
        self.assertEqual(Vehicle.objects.count(), 2)

    def test_missing_workshop_never_creates_a_vehicle(self):
        owner = User.objects.create_user(username='vehicle-no-workshop', role='workshop_admin')
        self.client.force_login(owner)
        self.assertContains(self.client.get(self.add_url), 'Workshop not configured')
        self.assertContains(self.post_vehicle(), 'Workshop not configured')
        self.assertEqual(self.client.get(self.detail_url).status_code, 404)
        self.assertEqual(Vehicle.objects.count(), 2)

    def test_vehicle_get_requests_are_read_only_and_no_management_routes_exist(self):
        before = list(Vehicle.objects.values())
        self.client.get(self.add_url, self.data)
        self.client.get(self.detail_url)
        self.assertEqual(list(Vehicle.objects.values()), before)
        for suffix in ('edit/', 'delete/'):
            self.assertEqual(self.client.get(self.detail_url + suffix).status_code, 404)

    def test_inconsistent_external_vehicle_cannot_expose_another_workshops_customer(self):
        Vehicle.objects.filter(pk=self.vehicle.pk).update(customer=self.other_customer)
        self.assertEqual(self.client.get(self.detail_url).status_code, 404)
