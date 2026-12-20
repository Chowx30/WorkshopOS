from datetime import datetime, time, timezone as utc_timezone
from decimal import Decimal
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.test import Client, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.models import User
from customers.models import WorkshopCustomer

from .models import Workshop, WorkshopService
from .operating_hours import WEEKDAYS, save_weekly_operating_hours


class WorkshopDiscoveryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.customer = User.objects.create_user(username='discovery-car-owner')
        cls.primary = cls.workshop('Zeta Garage', area='Banani', city='Dhaka', latitude=Decimal('23.800000'), longitude=Decimal('90.400000'))
        cls.alphabetical = cls.workshop('alpha Orchard', area='Old Town', city='Chattogram', latitude=Decimal('0'), longitude=Decimal('0'))
        cls.hidden = cls.workshop('Hidden garage', is_discoverable=False)
        cls.inactive = cls.workshop('Inactive garage', is_active=False)
        cls.no_location = cls.workshop('No workshop map', latitude=None, longitude=None, is_discoverable=False)
        for name, pricing, price in (
            ('Brake Tune-up', 'fixed', '1200.50'), ('Brake Repair', 'starting_from', '450.00'), ('Brake Review', 'inspection', None),
        ):
            cls.service(cls.primary, name, pricing_type=pricing, base_price=price)
        cls.service(cls.primary, 'PRIVATE-RETIRED-SERVICE', category='body_paint', is_active=False)
        WorkshopCustomer.objects.create(workshop=cls.primary, full_name='PRIVATE-WALK-IN', phone='01700000001', notes='PRIVATE-CUSTOMER-NOTES')

    @classmethod
    def workshop(cls, name, **overrides):
        # Login email differs from the workshop's explicitly public contact address.
        owner = User.objects.create_user(username=f'discovery-owner-{User.objects.count()}', email='private-owner@example.invalid', role=User.Role.WORKSHOP_ADMIN)
        return Workshop.objects.create(owner=owner, name=name, **{
            'latitude': Decimal('23.70'), 'longitude': Decimal('90.40'), 'is_discoverable': True,
            'description': 'Fictional workshop description', 'address': 'Public workshop address',
            'phone': '01700000000', 'email': 'public-workshop@example.invalid', **overrides,
        })

    @classmethod
    def service(cls, workshop, name, **overrides):
        return WorkshopService.objects.create(workshop=workshop, name=name, **{
            'category': 'brakes', 'pricing_type': 'inspection', 'duration_minutes': 50,
            'description': 'Description of an active service', **overrides,
        })

    def setUp(self):
        self.client.force_login(self.customer)
        self.directory = reverse('customer_portal:workshop_discovery')
        self.edit = reverse('workshops:edit')
        self.preview = reverse('workshops:discovery_preview')

    def detail(self, workshop):
        return reverse('customer_portal:workshop_detail', args=[workshop.pk])

    def profile_data(self, **overrides):
        return {'name': 'Owner saved workshop', 'latitude': '23.830002', 'longitude': '90.423456', **overrides}

    def test_location_fields_validate_pairs_ranges_defaults_and_zero(self):
        owner = User.objects.create_user(username='location-validation-owner', role=User.Role.WORKSHOP_ADMIN)
        workshop = Workshop.objects.create(owner=owner, name='Unpublished by default')
        self.assertFalse(workshop.is_discoverable)
        self.assertIsNone(workshop.latitude)
        self.assertIsNone(workshop.longitude)
        for fields in (
            {'latitude': Decimal('90.1'), 'longitude': Decimal('0')}, {'latitude': Decimal('0'), 'longitude': Decimal('-180.1')},
            {'latitude': Decimal('0')}, {'longitude': Decimal('0')}, {'is_discoverable': True},
        ):
            with self.subTest(fields=fields):
                invalid = Workshop(owner=owner, name='Invalid', **fields)
                # Reuse the existing row to separate coordinate checks from owner uniqueness.
                invalid.pk = workshop.pk
                with self.assertRaises(ValidationError):
                    invalid.full_clean()
                with self.assertRaises(IntegrityError), transaction.atomic():
                    Workshop.objects.filter(pk=workshop.pk).update(**fields)
        for latitude, longitude in ((Decimal('0'), Decimal('0')), (Decimal('-90'), Decimal('180'))):
            workshop.latitude, workshop.longitude = latitude, longitude
            workshop.is_discoverable = True
            workshop.full_clean()
            workshop.save(update_fields=['latitude', 'longitude', 'is_discoverable'])

    def test_owner_saves_zero_location_and_controls_public_listing(self):
        owner = self.no_location.owner
        self.client.force_login(owner)
        self.assertContains(self.client.get(self.edit), 'Select the workshop location')
        self.assertIsNone(Workshop.objects.get(owner=owner).latitude)
        data = self.profile_data(latitude='0', longitude='0', is_discoverable='on')
        self.assertRedirects(self.client.post(self.edit, data), reverse('workshops:profile'))
        self.no_location.refresh_from_db()
        self.assertEqual((self.no_location.latitude, self.no_location.longitude), (0, 0))
        self.assertTrue(self.no_location.is_discoverable)
        self.client.force_login(self.customer)
        self.assertEqual(self.client.get(self.detail(self.no_location)).status_code, 200)
        self.client.force_login(owner)
        data.pop('is_discoverable')
        self.assertEqual(self.client.post(self.edit, data).status_code, 302)
        self.client.force_login(self.customer)
        self.assertEqual(self.client.get(self.detail(self.no_location)).status_code, 404)

    def test_owner_invalid_and_forged_edits_do_not_modify_either_workshop(self):
        self.client.force_login(self.primary.owner)
        snapshot = list(Workshop.objects.values())
        invalid = (
            ({'latitude': '91'}, 'latitude'), ({'longitude': '181'}, 'longitude'), ({'latitude': ''}, 'latitude'),
            ({'latitude': '', 'longitude': '', 'is_discoverable': 'on'}, 'latitude'),
            ({'latitude': '23.1111117'}, 'latitude'), ({'workshop_id': self.hidden.pk}, '__all__'),
            ({'owner_id': self.hidden.owner_id}, '__all__'),
        )
        for overrides, field in invalid:
            with self.subTest(overrides=overrides):
                response = self.client.post(self.edit, self.profile_data(**overrides))
                self.assertIn(field, response.context['form'].errors)
                self.assertEqual(list(Workshop.objects.values()), snapshot)
        self.assertEqual(self.client.post(self.edit + f'?workshop_id={self.hidden.pk}', {'name': 'Legacy profile update'}).status_code, 302)
        self.primary.refresh_from_db()
        self.assertEqual(self.primary.name, 'Legacy profile update')
        self.assertEqual(self.primary.latitude, Decimal('23.800000'))
        self.assertTrue(self.primary.is_discoverable)
        self.assertEqual(Workshop.objects.get(pk=self.hidden.pk).name, self.hidden.name)

    def test_owner_preview_shows_owned_draft_only_and_csrf_protects_location(self):
        guarded = Client(enforce_csrf_checks=True)
        guarded.force_login(self.hidden.owner)
        response = guarded.get(self.preview, {'workshop_id': self.primary.pk})
        self.assertContains(response, 'Customer preview of your saved workshop profile')
        self.assertContains(response, self.hidden.name)
        self.assertNotContains(response, self.primary.name)
        self.assertEqual(guarded.post(self.edit, self.profile_data()).status_code, 403)
        self.assertEqual(self.client.get(self.preview).status_code, 403)
        self.assertEqual(self.client.post(self.edit, self.profile_data()).status_code, 403)

    def test_discovery_routes_require_customer_role_but_no_customer_record_or_vehicle(self):
        self.assertFalse(self.customer.workshop_customer_records.exists())
        self.assertFalse(self.customer.personal_vehicles.exists())
        self.assertContains(self.client.get(reverse('customer_portal:dashboard')), f'href="{self.directory}"')
        for url in (self.directory, self.detail(self.primary)):
            self.assertEqual(self.client.get(url).status_code, 200)
            self.assertEqual(Client().get(url).url, f'{reverse("accounts:login")}?next={url}')
        self.client.force_login(self.primary.owner)
        self.assertEqual(self.client.get(self.directory).status_code, 403)
        self.assertEqual(self.client.get(self.detail(self.primary)).status_code, 403)

    def test_directory_and_direct_urls_exclude_hidden_inactive_and_unlocated_workshops(self):
        response = self.client.get(self.directory)
        self.assertEqual([item['name'] for item in response.context['records']], [self.alphabetical.name, self.primary.name])
        markers = response.context['markers']
        self.assertEqual({marker['id'] for marker in markers}, {str(self.primary.pk), str(self.alphabetical.pk)})
        self.assertEqual(markers[0]['coordinates'], [0.0, 0.0])
        for excluded in (self.hidden, self.inactive, self.no_location):
            self.assertNotContains(response, excluded.name)
            self.assertEqual(self.client.get(self.detail(excluded)).status_code, 404)
        self.assertEqual(self.client.get(self.directory, {'q': 'Hidden garage'}).context['records'], [])
        self.assertEqual(self.client.post(self.directory).status_code, 405)

    def test_search_category_empty_and_fragment_use_only_active_services(self):
        for query, category in (('ZETA', ''), ('BANANI', ''), ('Dhaka', ''), ('Brake', ''), ('Brake', 'brakes')):
            with self.subTest(query=query, category=category):
                response = self.client.get(self.directory, {'q': query, 'category': category})
                self.assertEqual([item['id'] for item in response.context['records']], [self.primary.pk])
        for filters in ({'q': 'PRIVATE-RETIRED-SERVICE'}, {'category': 'body_paint'}, {'q': 'unknown'}, {'category': 'invalid'}):
            self.assertNotContains(self.client.get(self.directory, filters), self.primary.name)
        result = self.client.get(self.directory, {'category': 'brakes'}, HTTP_X_WORKSHOP_RESULTS='1')
        self.assertTemplateUsed(result, 'accounts/workshop_discovery_results.html')
        self.assertTemplateNotUsed(result, 'base.html')
        self.assertContains(result, self.primary.name)

    def test_open_now_uses_dhaka_hours_and_excludes_unconfigured_workshops(self):
        save_weekly_operating_hours(self.primary, {
            day: {'is_closed': False, 'opens_at': time(9), 'closes_at': time(17)} for day in WEEKDAYS
        })
        for hour, expected in ((2, []), (3, [self.primary.pk]), (11, [])):
            instant = datetime(2026, 12, 14, hour, tzinfo=utc_timezone.utc)
            with patch('workshops.discovery.timezone.now', return_value=instant):
                response = self.client.get(self.directory, {'open_now': 'on'})
            self.assertEqual([item['id'] for item in response.context['records']], expected)
        response = self.client.get(self.detail(self.primary))
        self.assertContains(response, 'Monday')
        self.assertContains(response, 'Asia/Dhaka')
        self.assertContains(self.client.get(self.detail(self.alphabetical)), 'Operating hours not configured')

    def test_public_page_uses_allowlist_prices_and_destination_only_directions(self):
        response = self.client.get(self.detail(self.primary), {'lat': '17.123456', 'lng': '99.765432'})
        data = response.context['public_workshop']
        params = parse_qs(urlsplit(data['directions']).query)
        self.assertEqual(params, {'api': ['1'], 'destination': ['23.800000,90.400000'], 'travelmode': ['driving']})
        for expected in ('BDT 1,200.50', 'Starting from BDT 450.00', 'Price on inspection', '50 minutes estimated',
                         'public-workshop@example.invalid', 'Public workshop address', 'Description of an active service'):
            self.assertContains(response, expected)
        for private in ('private-owner@example.invalid', 'PRIVATE-WALK-IN', 'PRIVATE-CUSTOMER-NOTES', 'PRIVATE-RETIRED-SERVICE', '17.123456', '99.765432'):
            self.assertNotContains(response, private)
        self.assertNotIn('owner', data)
        self.assertIn('no-store', response.headers['Cache-Control'])
        self.assertEqual(response.headers['Referrer-Policy'], 'strict-origin-when-cross-origin')

    def test_safe_text_and_marker_payload_contains_only_public_summary(self):
        fake_markup = '</script><img src=x onerror=alert(1)>'
        Workshop.objects.filter(pk=self.primary.pk).update(name=fake_markup)
        response = self.client.get(self.directory)
        self.assertContains(response, '&lt;/script&gt;&lt;img')
        self.assertContains(response, r'\u003C/script\u003E\u003Cimg')
        self.assertNotContains(response, fake_markup)
        self.assertEqual(set(response.context['markers'][0]), {'id', 'name', 'area', 'city', 'coordinates', 'hours_label', 'url'})
        self.assertNotContains(response, 'public-workshop@example.invalid')

    def test_directory_query_count_stays_bounded_as_results_grow(self):
        with CaptureQueriesContext(connection) as initial:
            self.client.get(self.directory)
        for number in range(4):
            self.service(self.workshop(f'Extra workshop {number}'), 'Fictional service')
        with CaptureQueriesContext(connection) as expanded:
            self.client.get(self.directory)
        self.assertEqual(len(initial), len(expanded))
        self.assertLessEqual(len(expanded), 7)
        self.assertFalse(any('customer_records' in query['sql'] or 'assistant_' in query['sql'] for query in expanded))

    @override_settings(WORKSHOP_MAP_TILE_URL='https://tiles.example.invalid/{z}/{x}/{y}.png', WORKSHOP_MAP_ATTRIBUTION='Example attribution')
    def test_tile_provider_is_configurable(self):
        response = self.client.get(self.directory)
        self.assertContains(response, 'https://tiles.example.invalid/{z}/{x}/{y}.png')
        self.assertContains(response, 'Example attribution')
