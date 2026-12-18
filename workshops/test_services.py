from decimal import Decimal
from sqlite3 import IntegrityError as SQLiteIntegrityError
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import User

from .models import ServiceCategory, ServicePricingType, Workshop, WorkshopService
from .validation import DUPLICATE_SERVICE_NAME, SERVICE_NAME_CONSTRAINT


class WorkshopServiceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username='services-owner', role=User.Role.WORKSHOP_ADMIN)
        cls.other_owner = User.objects.create_user(username='other-services-owner', role=User.Role.WORKSHOP_ADMIN)
        cls.workshop = Workshop.objects.create(owner=cls.owner, name='Fictional Main Garage')
        cls.other_workshop = Workshop.objects.create(owner=cls.other_owner, name='Other Garage')
        cls.service = WorkshopService.objects.create(
            workshop=cls.workshop, name='Oil and Filter Change', category=ServiceCategory.GENERAL_MAINTENANCE,
            pricing_type=ServicePricingType.FIXED, base_price=Decimal('1500.00'), duration_minutes=45,
        )
        cls.foreign = WorkshopService.objects.create(
            workshop=cls.other_workshop, name='Foreign Private Diagnostic', category=ServiceCategory.DIAGNOSTICS,
            pricing_type=ServicePricingType.INSPECTION, duration_minutes=30,
        )

    def setUp(self):
        self.client.force_login(self.owner)
        self.add = reverse('workshops:service_add')
        self.directory = reverse('workshops:services')
        self.profile = reverse('workshops:profile')
        self.hours = reverse('workshops:hours')
        self.data = {
            'name': 'Brake inspection', 'category': ServiceCategory.BRAKES, 'description': 'Inspect pads and discs.',
            'pricing_type': ServicePricingType.STARTING_FROM, 'base_price': '500.25', 'duration_minutes': '35',
        }

    def service_url(self, action, service=None):
        return reverse(f'workshops:service_{action}', args=[(service or self.service).pk])

    def test_create_defaults_to_active_and_edit_preserves_status_workshop_and_identity(self):
        response = self.client.post(self.add, self.data)
        new = WorkshopService.objects.get(name=self.data['name'])
        self.assertRedirects(response, self.service_url('detail', new))
        self.assertEqual(new.workshop, self.workshop)
        self.assertTrue(new.is_active)
        self.assertEqual(new.base_price, Decimal('500.25'))
        self.assertEqual(new.duration_minutes, 35)
        self.client.post(self.service_url('status', new), {'status': 'inactive'})
        changed = {**self.data, 'name': 'Brake check', 'description': 'Updated workflow.', 'duration_minutes': 55}
        self.assertRedirects(self.client.post(self.service_url('edit', new), changed), self.service_url('detail', new))
        created_at = new.created_at
        new.refresh_from_db()
        self.assertEqual(new.name, 'Brake check')
        self.assertEqual(new.description, 'Updated workflow.')
        self.assertEqual(new.workshop, self.workshop)
        self.assertFalse(new.is_active)
        self.assertEqual(new.created_at, created_at)
        self.assertGreater(new.updated_at, created_at)

    def test_catalog_renders_workshop_counts_and_all_pricing_types(self):
        WorkshopService.objects.create(workshop=self.workshop, name='Inspection estimate', category=ServiceCategory.INSPECTION,
                                       pricing_type=ServicePricingType.INSPECTION, duration_minutes=20, is_active=False)
        self.client.post(self.add, self.data)
        response = self.client.get(self.directory)
        self.assertEqual(response.context['summary'], {'total': 3, 'active': 2, 'inactive': 1})
        for text in ('Fixed price', 'Starting from BDT 500.25', 'Price on inspection', '45 min', 'View', 'Edit', 'Activate'):
            self.assertContains(response, text)
        self.assertNotContains(response, self.foreign.name)
        self.assertContains(response, f'href="{self.directory}" aria-current="page"')

    def test_all_requested_categories_are_supported(self):
        response = self.client.get(self.add)
        labels = ('General Maintenance', 'Engine', 'Transmission', 'Electrical and Electronics', 'Hybrid and EV',
                  'Diagnostics', 'Brakes', 'Suspension', 'Air Conditioning', 'Tyres and Wheels', 'Body and Paint',
                  'Inspection', 'Other')
        self.assertEqual(tuple(ServiceCategory.labels), labels)
        for label in labels:
            self.assertContains(response, label)
        for category in ServiceCategory.values:
            self.assertEqual(self.client.post(self.add, {**self.data, 'name': category, 'category': category}).status_code, 302)

    def test_inspection_may_omit_price_and_other_prices_accept_zero(self):
        for pricing, price in ((ServicePricingType.INSPECTION, ''), (ServicePricingType.FIXED, '0'), (ServicePricingType.STARTING_FROM, '0')):
            with self.subTest(pricing=pricing):
                response = self.client.post(self.add, {**self.data, 'name': pricing, 'pricing_type': pricing, 'base_price': price})
                self.assertEqual(response.status_code, 302)
                service = WorkshopService.objects.get(workshop=self.workshop, name=pricing)
                self.assertEqual(service.base_price, None if not price else Decimal('0.00'))
                self.assertContains(self.client.get(response.url), 'Price on inspection' if not price else 'BDT 0.00')

    def test_invalid_prices_names_categories_and_durations_do_not_save(self):
        invalid = (
            ('name', ' \t '), ('name', 'x' * 161), ('category', 'unlisted'), ('pricing_type', 'unlisted'),
            ('base_price', ''), ('base_price', '-0.01'), ('base_price', '1.123'), ('base_price', '10000000000'),
            ('base_price', 'NaN'), ('duration_minutes', '0'), ('duration_minutes', '-1'), ('duration_minutes', '1.5'),
        )
        for field, value in invalid:
            with self.subTest(field=field, value=value):
                response = self.client.post(self.add, {**self.data, field: value})
                self.assertIn(field, response.context['form'].errors)
        response = self.client.post(self.add, {**self.data, 'pricing_type': ServicePricingType.INSPECTION, 'base_price': '-1'})
        self.assertIn('base_price', response.context['form'].errors)
        self.assertEqual(WorkshopService.objects.count(), 2)

    def test_model_validation_and_database_constraints_protect_service_data(self):
        for fields in ({'base_price': None}, {'base_price': Decimal('-1')}, {'name': '   '}, {'category': 'invalid'},
                       {'pricing_type': 'absent'}, {'duration_minutes': 0}):
            with self.subTest(fields=fields):
                service = WorkshopService.objects.get(pk=self.service.pk)
                for key, value in fields.items():
                    setattr(service, key, value)
                with self.assertRaises(ValidationError):
                    service.full_clean()
                with self.assertRaises(IntegrityError), transaction.atomic():
                    WorkshopService.objects.filter(pk=service.pk).update(**fields)
        with self.assertRaises(ProtectedError):
            self.workshop.delete()

    def test_trimmed_case_insensitive_names_are_unique_within_each_workshop(self):
        duplicate = '  OIL and Filter CHANGE  '
        response = self.client.post(self.add, {**self.data, 'name': duplicate})
        self.assertContains(response, DUPLICATE_SERVICE_NAME)
        with self.assertRaises(IntegrityError), transaction.atomic():
            WorkshopService.objects.create(workshop=self.workshop, name=duplicate, category=ServiceCategory.ENGINE,
                                           duration_minutes=60, pricing_type=ServicePricingType.INSPECTION)
        changed = self.client.post(self.service_url('edit'), {**self.data, 'name': duplicate})
        self.assertRedirects(changed, self.service_url('detail'))
        self.service.refresh_from_db()
        self.assertEqual(self.service.name, duplicate.strip())
        self.client.force_login(self.other_owner)
        self.assertEqual(self.client.post(self.add, {**self.data, 'name': duplicate}).status_code, 302)
        self.assertEqual(WorkshopService.objects.filter(name=duplicate.strip()).count(), 2)

    def test_duplicate_submit_and_database_race_return_a_form_error(self):
        self.assertEqual(self.client.post(self.add, self.data).status_code, 302)
        self.assertContains(self.client.post(self.add, self.data), DUPLICATE_SERVICE_NAME)
        self.assertContains(self.client.post(self.service_url('edit'), self.data), DUPLICATE_SERVICE_NAME)
        conflict = IntegrityError('duplicate index')
        conflict.__cause__ = SQLiteIntegrityError(f"UNIQUE constraint failed: index '{SERVICE_NAME_CONSTRAINT}'")
        with patch.object(WorkshopService, 'save', side_effect=conflict):
            response = self.client.post(self.add, {**self.data, 'name': 'Available during validation'})
        self.assertContains(response, DUPLICATE_SERVICE_NAME)
        self.assertEqual(WorkshopService.objects.count(), 3)

    def test_status_requires_explicit_post_and_is_idempotent(self):
        status_url = self.service_url('status')
        self.assertEqual(self.client.get(status_url).status_code, 405)
        self.assertEqual(self.client.post(status_url, {'status': 'toggle'}).status_code, 400)
        for value, active in (('inactive', False), ('active', True)):
            self.assertRedirects(self.client.post(status_url, {'status': value}), self.service_url('detail'))
            self.service.refresh_from_db()
            self.assertEqual(self.service.is_active, active)
            changed_at = self.service.updated_at
            self.assertEqual(self.client.post(status_url, {'status': value}).status_code, 302)
            self.service.refresh_from_db()
            self.assertEqual(self.service.updated_at, changed_at)
        self.assertEqual(self.client.delete(self.service_url('detail')).status_code, 405)
        self.assertEqual(self.client.get(self.service_url('detail') + 'delete/').status_code, 404)

    def test_search_filters_and_pagination_stay_within_workshop(self):
        WorkshopService.objects.bulk_create([
            WorkshopService(workshop=self.workshop, name=f'Brake service {index:02}', category=ServiceCategory.BRAKES,
                            pricing_type=ServicePricingType.INSPECTION, duration_minutes=30)
            for index in range(13)
        ])
        filters = {'q': 'BRAKE', 'category': 'brakes', 'status': 'active'}
        response = self.client.get(self.directory, filters)
        self.assertEqual(len(response.context['services']), 12)
        self.assertEqual(response.context['summary']['total'], 14)
        self.assertContains(response, 'q=BRAKE&amp;category=brakes&amp;status=active&amp;page=2')
        second = self.client.get(self.directory, {**filters, 'page': 2})
        self.assertEqual([service.name for service in second.context['services']], ['Brake service 12'])
        for key, value in (('q', self.foreign.name), ('category', 'diagnostics'), ('status', 'inactive')):
            self.assertContains(self.client.get(self.directory, {key: value}), 'No services match these filters.')
        self.assertContains(self.client.get(self.directory, {'category': 'bogus'}), 'Correct the filters to search again.')

    def test_empty_workshop_has_distinct_message(self):
        WorkshopService.objects.filter(workshop=self.workshop).delete()
        self.assertContains(self.client.get(self.directory), 'No services added yet.')

    def test_profile_shows_active_services_and_services_nav_is_owner_only(self):
        self.client.post(self.add, self.data)
        self.client.post(self.service_url('status'), {'status': 'inactive'})
        response = self.client.get(self.profile)
        self.assertEqual(response.context['active_service_count'], 1)
        self.assertContains(response, self.data['name'])
        self.assertContains(response, 'Manage Services')
        self.assertContains(response, 'Edit Operating Hours')
        self.assertNotContains(response, self.service.name)
        self.assertNotContains(response, self.foreign.name)
        self.assertContains(self.client.get(reverse('workshops:dashboard')), f'href="{self.directory}"')
        self.client.force_login(User.objects.create_user(username='catalog-car-owner'))
        self.assertNotContains(self.client.get(reverse('customer_portal:dashboard')), f'href="{self.directory}"')

    def test_all_routes_check_roles_and_missing_workshops(self):
        urls = (self.directory, self.add, self.hours, self.service_url('detail'), self.service_url('edit'))
        status = self.service_url('status')
        anonymous = Client()
        for url in urls:
            self.assertRedirects(anonymous.get(url), f'{reverse("accounts:login")}?next={url}', fetch_redirect_response=False)
        self.assertEqual(anonymous.post(status, {'status': 'inactive'}).status_code, 302)
        for role in (User.Role.CUSTOMER, User.Role.TECHNICIAN, User.Role.SERVICE_ADVISOR, User.Role.INVENTORY_BILLING):
            user = User.objects.create_user(username=f'{role}-catalog', role=role, is_staff=True)
            self.client.force_login(user)
            for url in urls:
                self.assertEqual(self.client.get(url).status_code, 403)
            self.assertEqual(self.client.post(status, {'status': 'inactive'}).status_code, 403)
        self.client.force_login(User.objects.create_user(username='no-workshop-catalog', role=User.Role.WORKSHOP_ADMIN))
        for url in (self.directory, self.add, self.hours):
            self.assertContains(self.client.get(url), 'Workshop not configured')
        self.assertContains(self.client.post(self.add, self.data), 'Workshop not configured')
        self.assertEqual(self.client.get(self.service_url('detail')).status_code, 404)
        self.assertEqual(self.client.post(status, {'status': 'inactive'}).status_code, 404)
        self.assertEqual(WorkshopService.objects.count(), 2)

    def test_foreign_ids_forged_fields_and_unsafe_methods_cannot_write(self):
        for action in ('detail', 'edit'):
            self.assertEqual(self.client.get(self.service_url(action, self.foreign)).status_code, 404)
        self.assertEqual(self.client.post(self.service_url('edit', self.foreign), self.data).status_code, 404)
        self.assertEqual(self.client.post(self.service_url('status', self.foreign), {'status': 'inactive'}).status_code, 404)
        for url in (self.add, self.service_url('edit')):
            for field in ('workshop', 'workshop_id', 'owner_id', 'is_active', 'next'):
                self.assertTrue(self.client.post(url, {**self.data, field: self.other_workshop.pk}).context['form'].non_field_errors())
        self.assertEqual(self.client.post(self.service_url('status'), {'status': 'inactive', 'workshop_id': self.other_workshop.pk}).status_code, 400)
        self.assertEqual(self.client.put(self.service_url('edit'), self.data).status_code, 405)
        self.assertTrue(WorkshopService.objects.filter(pk=self.foreign.pk, is_active=True).exists())
        self.assertEqual(WorkshopService.objects.count(), 2)

    def test_csrf_and_get_requests_cannot_change_records(self):
        guarded = Client(enforce_csrf_checks=True)
        guarded.force_login(self.owner)
        snapshot = list(WorkshopService.objects.values())
        for url in (self.directory, self.add, self.service_url('detail'), self.service_url('edit')):
            result = guarded.get(url, {'workshop_id': self.other_workshop.pk, 'status': 'inactive'})
            self.assertEqual(result.status_code, 200)
            self.assertIn('no-store', result.headers['Cache-Control'])
        for url in (self.add, self.service_url('edit'), self.service_url('status'), self.hours):
            self.assertEqual(guarded.post(url, self.data).status_code, 403)
        self.assertEqual(list(WorkshopService.objects.values()), snapshot)
