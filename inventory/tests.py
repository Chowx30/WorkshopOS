from django.test import TestCase

# Create your tests here.
import csv
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.test import Client, SimpleTestCase, TestCase
from django.urls import resolve, reverse
from django.utils import timezone

from workshops.models import Workshop

from .csv_utils import safe_csv_text
from .forms import InventoryItemForm
from .models import InventoryItem
from .views import InventoryCreateView, InventoryExportView, InventoryListView, InventoryUpdateView


User = get_user_model()


class StockCalculationTests(SimpleTestCase):
    def test_status_thresholds_prioritize_zero_and_include_the_reorder_boundary(self):
        for quantity, reorder, status in (
            (0, 0, 'Out of Stock'), (0, 10, 'Out of Stock'),
            (1, 10, 'Low Stock'), (10, 10, 'Low Stock'),
            (11, 10, 'In Stock'), (1, 0, 'In Stock'),
        ):
            with self.subTest(quantity=quantity, reorder=reorder):
                self.assertEqual(InventoryItem(quantity=quantity, reorder_level=reorder).stock_status, status)

    def test_item_value_uses_exact_decimal_arithmetic(self):
        item = InventoryItem(quantity=3, unit_price=Decimal('0.10'))
        self.assertEqual(item.total_value, Decimal('0.30'))
        self.assertIsInstance(item.total_value, Decimal)
        self.assertEqual(InventoryItem(quantity=0, unit_price='99.99').total_value, Decimal('0.00'))

    def test_csv_formula_prefixes_and_leading_control_characters_are_escaped(self):
        for value in ('=1+1', '+SUM(1,2)', '-1+2', '@SUM(1,2)', '\tformula', '\rformula', '\nformula', '  =1+1', '\x00\ufeff=1+1'):
            with self.subTest(value=value):
                self.assertEqual(safe_csv_text(value), "'" + value)
        self.assertEqual(safe_csv_text('Normal part'), 'Normal part')
        self.assertEqual(safe_csv_text('123-ABC'), '123-ABC')


class InventoryModelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username='inventory-model-owner', role=User.Role.WORKSHOP_ADMIN)
        cls.other_owner = User.objects.create_user(username='other-inventory-model-owner', role=User.Role.WORKSHOP_ADMIN)
        cls.workshop = Workshop.objects.create(name='Model workshop A', owner=cls.owner)
        cls.other_workshop = Workshop.objects.create(name='Model workshop B', owner=cls.other_owner)

    def make_item(self, **overrides):
        item = InventoryItem(**{'workshop': self.workshop, 'part_name': 'Oil Filter', 'part_number': 'OF-001', **overrides})
        item.full_clean()
        item.save()
        return item

    def test_item_defaults_and_reverse_relationship(self):
        item = self.make_item()
        item.refresh_from_db()

        self.assertEqual(list(self.workshop.inventory_items.all()), [item])
        self.assertEqual(item.quantity, 0)
        self.assertEqual(item.reorder_level, 0)
        self.assertIsNone(item.target_stock)
        self.assertEqual(item.unit_price, Decimal('0.00'))
        self.assertEqual(item.stock_status, 'Out of Stock')
        self.assertIsNotNone(item.created_at)
        self.assertIsNotNone(item.updated_at)
        self.assertEqual(str(item), 'Oil Filter (OF-001)')

    def test_model_rejects_negative_values_and_invalid_required_fields(self):
        for field, value in (
            ('quantity', -1), ('reorder_level', -1), ('target_stock', -1),
            ('unit_price', Decimal('-0.01')), ('unit_price', Decimal('1.001')),
            ('part_name', ''), ('part_name', '   '), ('part_name', 'x' * 256),
            ('part_number', ''), ('part_number', '\t\n'), ('part_number', 'x' * 101),
            ('category', 'x' * 101), ('brand', 'x' * 101), ('storage_location', 'x' * 101),
        ):
            with self.subTest(field=field):
                item = InventoryItem(**{'workshop': self.workshop, 'part_name': 'Valid', 'part_number': 'VALID', field: value})
                with self.assertRaises(ValidationError) as error:
                    item.full_clean()
                self.assertIn(field, error.exception.message_dict)

    def test_database_constraints_reject_negative_values_and_empty_required_fields(self):
        for overrides in (
            {'quantity': -1}, {'reorder_level': -1}, {'target_stock': -1},
            {'unit_price': Decimal('-0.01')}, {'part_name': ''}, {'part_number': ''}, {'workshop': None},
        ):
            with self.subTest(overrides=overrides):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    InventoryItem.objects.create(**{'workshop': self.workshop, 'part_name': 'Valid', 'part_number': 'VALID', **overrides})

    def test_part_numbers_are_unique_per_workshop_even_with_different_case_or_spaces(self):
        self.make_item()
        for number in ('OF-001', 'of-001', ' OF-001 '):
            with self.subTest(number=number):
                with self.assertRaises(ValidationError):
                    InventoryItem(workshop=self.workshop, part_name='Duplicate', part_number=number).full_clean()
                with self.assertRaises(IntegrityError), transaction.atomic():
                    InventoryItem.objects.create(workshop=self.workshop, part_name='Duplicate', part_number=number)

    def test_different_workshops_can_use_the_same_part_number(self):
        first = self.make_item()
        second = self.make_item(workshop=self.other_workshop)

        self.assertNotEqual(first.pk, second.pk)
        self.assertEqual(first.part_number, second.part_number)

    def test_existing_item_validates_without_conflicting_with_itself(self):
        item = self.make_item()
        item.part_name = 'Updated Filter'
        item.full_clean()
        item.save()
        item.refresh_from_db()

        self.assertEqual(item.part_name, 'Updated Filter')

    def test_workshop_deletion_is_protected(self):
        item = self.make_item()

        with self.assertRaises(ProtectedError):
            self.workshop.delete()

        self.assertTrue(InventoryItem.objects.filter(pk=item.pk).exists())

    def test_target_stock_can_be_absent_or_zero(self):
        first = self.make_item()
        second = self.make_item(part_number='ZERO', target_stock=0)

        self.assertIsNone(first.target_stock)
        self.assertEqual(second.target_stock, 0)

    def test_workshop_reference_must_exist(self):
        item = InventoryItem(workshop_id=999999, part_name='Unknown workshop', part_number='UNKNOWN')
        with self.assertRaises(ValidationError) as error:
            item.full_clean()
        self.assertIn('workshop', error.exception.message_dict)


class InventoryPageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username='inventory-owner', role=User.Role.WORKSHOP_ADMIN)
        cls.other_owner = User.objects.create_user(username='other-inventory-owner', role=User.Role.WORKSHOP_ADMIN)
        cls.unconfigured = User.objects.create_user(username='unconfigured-inventory-admin', role=User.Role.WORKSHOP_ADMIN)
        cls.workshop = Workshop.objects.create(name='Workshop A', owner=cls.owner)
        cls.other_workshop = Workshop.objects.create(name='Workshop B', owner=cls.other_owner)
        cls.item = InventoryItem.objects.create(
            workshop=cls.workshop, part_name='Oil Filter', part_number='OF-001', category='Filters',
            brand='FilterCo', quantity=3, reorder_level=3, target_stock=12, unit_price=Decimal('0.10'), storage_location='Shelf A',
        )
        cls.in_stock = InventoryItem.objects.create(
            workshop=cls.workshop, part_name='Brake Pad', part_number='BP-001', category='Brakes',
            brand='BrakeCo', quantity=5, reorder_level=2, unit_price=Decimal('100.25'), storage_location='Shelf B',
        )
        cls.out_of_stock = InventoryItem.objects.create(
            workshop=cls.workshop, part_name='Air Filter', part_number='AF-001', category='Filters',
            brand='FilterCo', quantity=0, reorder_level=4, unit_price=Decimal('50.00'), storage_location='Shelf A',
        )
        cls.foreign_item = InventoryItem.objects.create(
            workshop=cls.other_workshop, part_name='Private Foreign Part', part_number='PRIVATE', category='Secret Category',
            brand='Secret Brand', quantity=100, reorder_level=200, unit_price=Decimal('9999.99'), storage_location='Secret Location',
        )
        cls.roles = {
            role: User.objects.create_user(username=f'inventory-{role}', role=role)
            for role in (*[role for role in User.Role if role != User.Role.WORKSHOP_ADMIN], 'unknown')
        }

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(self.owner)
        self.list_url = reverse('inventory:list')
        self.add_url = reverse('inventory:add')
        self.edit_url = reverse('inventory:edit', args=[self.item.pk])
        self.export_url = reverse('inventory:export')
        self.data = {
            'part_name': 'New Spark Plug', 'part_number': 'SP-001', 'category': 'Ignition', 'brand': 'SparkCo',
            'description': 'A replacement spark plug.', 'quantity': 8, 'reorder_level': 3,
            'target_stock': 15, 'unit_price': '125.50', 'storage_location': 'Shelf C',
        }

    def snapshot(self):
        return list(InventoryItem.objects.order_by('pk').values())

    def token(self):
        return self.client.cookies[settings.CSRF_COOKIE_NAME].value

    def post_item(self, url=None, **overrides):
        self.client.get(reverse('accounts:login'))
        if url == self.edit_url and 'revision' not in overrides:
            page = self.client.get(url)
            if page.context and page.context.get('form'):
                overrides['revision'] = page.context['form'].initial['revision']
        return self.client.post(url or self.add_url, {**self.data, 'csrfmiddlewaretoken': self.token(), **overrides})

    def test_stale_inventory_form_preserves_changes_to_other_fields_and_conflicts_on_same_field(self):
        page = self.client.get(self.edit_url)
        revision = page.context['form'].initial['revision']
        original = {name: page.context['form'][name].value() or '' for name in self.data}
        self.item.billing_unit_price = Decimal('48.50')
        self.item.unit_price = Decimal('55.25')
        self.item.save(update_fields=['billing_unit_price', 'unit_price'])
        unchanged = {**original, 'quantity': self.item.quantity, 'part_name': 'Updated filter', 'billing_unit_price': ''}
        response = self.client.post(self.edit_url, {
            **unchanged, 'unit_price': '60.00', 'revision': revision, 'csrfmiddlewaretoken': self.token(),
        })
        self.assertContains(response, 'This field changed since you opened this item.')
        response = self.client.post(self.edit_url, {
            **unchanged, 'revision': revision, 'csrfmiddlewaretoken': self.token(),
        })
        self.assertEqual(response.status_code, 302)
        self.item.refresh_from_db()
        self.assertEqual((self.item.part_name, self.item.unit_price, self.item.billing_unit_price),
                         ('Updated filter', Decimal('55.25'), Decimal('48.50')))

    def test_routes_resolve_to_the_expected_views(self):
        for url, expected, view in (
            (self.list_url, '/inventory/', InventoryListView), (self.add_url, '/inventory/add/', InventoryCreateView),
            (self.edit_url, f'/inventory/{self.item.pk}/edit/', InventoryUpdateView),
            (self.export_url, '/inventory/export/', InventoryExportView),
        ):
            self.assertEqual(url, expected)
            self.assertIs(resolve(url).func.view_class, view)

    def test_directory_uses_real_owned_items_and_derived_statuses(self):
        response = self.client.get(self.list_url)

        self.assertEqual(list(response.context['items']), [self.out_of_stock, self.in_stock, self.item])
        for value in ('Part Name', 'Part Number', 'Category', 'Brand', 'Stock', 'Unit Price', 'Total Value', 'Location', 'Status', 'Edit Item', 'BDT', 'Target: 12'):
            self.assertContains(response, value)
        self.assertContains(response, 'Low Stock')
        self.assertContains(response, 'Out of Stock')
        self.assertContains(response, 'In Stock')
        self.assertNotContains(response, self.foreign_item.part_name)
        self.assertNotContains(response, self.foreign_item.brand)

    def test_summary_is_exact_and_scoped_to_the_entire_workshop(self):
        response = self.client.get(self.list_url, {'q': 'Oil'})

        self.assertEqual(len(response.context['items']), 1)
        self.assertEqual(response.context['summary']['total_items'], 3)
        self.assertEqual(response.context['summary']['low_stock'], 1)
        self.assertEqual(response.context['summary']['total_value'], Decimal('501.55'))
        self.assertIsInstance(response.context['summary']['total_value'], Decimal)

    def test_high_value_summary_does_not_lose_cents_through_floats(self):
        InventoryItem.objects.filter(workshop=self.workshop).delete()
        InventoryItem.objects.create(workshop=self.workshop, part_name='High value', part_number='HIGH', quantity=999999, unit_price=Decimal('9999999999.99'))

        response = self.client.get(self.list_url)

        self.assertEqual(response.context['summary']['total_value'], Decimal('9999989999990000.01'))

    def test_stock_tab_counts_are_scoped_and_independent_of_search(self):
        InventoryItem.objects.filter(pk=self.item.pk).update(created_at=timezone.now() - timedelta(days=8))

        response = self.client.get(self.list_url, {'q': 'Oil'})

        self.assertEqual(response.context['stock_counts'], {'in_stock': 1, 'out_of_stock': 1, 'recently_added': 2})
        self.assertContains(response, 'aria-label="Inventory navigation search"')
        self.assertContains(response, 'name="q" value="Oil"')

    def test_numbered_pagination_follows_the_current_page(self):
        InventoryItem.objects.bulk_create([
            InventoryItem(workshop=self.workshop, part_name=f'Numbered {index:03d}', part_number=f'NUM-{index}')
            for index in range(100)
        ])

        response = self.client.get(self.list_url, {'page': 6})

        self.assertEqual(list(response.context['page_links']), [1, '…', 5, 6, 7, '…', 11])
        self.assertContains(response, 'aria-current="page">6</span>')
        self.assertContains(response, 'Showing 51–60 of 103 items')

    def test_empty_inventory_shows_real_zero_totals_and_no_fabricated_suppliers(self):
        InventoryItem.objects.filter(workshop=self.workshop).delete()
        response = self.client.get(self.list_url)

        self.assertContains(response, 'Your inventory is empty')
        self.assertEqual(response.context['summary'], {'total_items': 0, 'low_stock': 0, 'total_value': Decimal('0.00')})
        for placeholder in ('Active Suppliers', 'Fast Moving', 'Slow Moving'):
            self.assertNotContains(response, placeholder)
        self.assertContains(response, 'Recently Added')

    def test_target_stock_is_shown_only_when_configured_including_zero(self):
        InventoryItem.objects.filter(pk=self.item.pk).update(target_stock=0)
        response = self.client.get(self.list_url)

        self.assertContains(response, 'Target: 0', count=1)
        self.assertNotContains(response, 'Target: None')

    def test_form_has_only_editable_fields_and_csrf(self):
        self.assertEqual(set(InventoryItemForm().fields), {*self.data, 'billing_unit_price'})
        for url in (self.add_url, self.edit_url):
            response = self.client.get(url)
            self.assertContains(response, 'name="csrfmiddlewaretoken"')
            for field in self.data:
                self.assertContains(response, f'name="{field}"')
            for field in ('workshop', 'workshop_id', 'stock_status', 'created_at', 'updated_at'):
                self.assertNotContains(response, f'name="{field}"')

    def test_creation_persists_details_and_assigns_workshop_on_the_server(self):
        user_count = User.objects.count()
        workshop_count = Workshop.objects.count()

        response = self.post_item(workshop=self.other_workshop.pk, workshop_id=self.other_workshop.pk, stock_status='In Stock', next='https://attacker.example/', is_staff='1', is_superuser='1')

        self.assertRedirects(response, self.list_url, fetch_redirect_response=False)
        item = InventoryItem.objects.get(part_number='SP-001')
        self.assertEqual(item.workshop, self.workshop)
        self.assertEqual(item.quantity, 8)
        self.assertEqual(item.unit_price, Decimal('125.50'))
        self.assertEqual(item.description, self.data['description'])
        self.assertEqual(item.storage_location, 'Shelf C')
        self.assertEqual(item.total_value, Decimal('1004.00'))
        self.assertEqual(User.objects.count(), user_count)
        self.assertEqual(Workshop.objects.count(), workshop_count)
        self.owner.refresh_from_db()
        self.assertFalse(self.owner.is_staff)
        self.assertFalse(self.owner.is_superuser)
        self.assertContains(self.client.get(self.list_url), InventoryCreateView.success_message)
        self.assertNotContains(self.client.get(self.list_url), InventoryCreateView.success_message)

    def test_edit_form_is_prefilled_and_edits_persist_without_changing_ownership(self):
        response = self.client.get(self.edit_url)
        self.assertEqual(response.context['form'].instance, self.item)
        created_at = self.item.created_at
        response = self.post_item(self.edit_url, workshop=self.other_workshop.pk, workshop_id=self.other_workshop.pk, created_at='2000-01-01T00:00:00Z')

        self.assertRedirects(response, self.list_url, fetch_redirect_response=False)
        self.item.refresh_from_db()
        self.assertEqual(self.item.part_number, 'SP-001')
        self.assertEqual(self.item.workshop, self.workshop)
        self.assertEqual(self.item.created_at, created_at)
        self.assertGreater(self.item.updated_at, created_at)
        self.assertEqual(self.item.reorder_level, 3)
        self.assertEqual(self.item.target_stock, 15)
        self.assertContains(self.client.get(self.list_url), InventoryUpdateView.success_message)

    def test_invalid_add_and_edit_data_never_changes_records(self):
        before = self.snapshot()
        for url in (self.add_url, self.edit_url):
            for field, value in (
                ('quantity', -1), ('quantity', '1.5'), ('reorder_level', -1), ('target_stock', -1),
                ('unit_price', '-0.01'), ('unit_price', '1.001'), ('unit_price', 'NaN'),
                ('part_name', ''), ('part_name', '   '), ('part_number', ''),
                ('part_number', 'x' * 101), ('brand', 'x' * 101), ('category', 'x' * 101),
            ):
                with self.subTest(url=url, field=field):
                    response = self.post_item(url, **{field: value})
                    self.assertEqual(response.status_code, 200)
                    self.assertIn(field, response.context['form'].errors)
                    self.assertContains(response, 'Please correct the errors below.')
                    self.assertEqual(self.snapshot(), before)

    def test_duplicate_part_numbers_are_rejected_by_both_write_views(self):
        before = self.snapshot()
        for url in (self.add_url, self.edit_url):
            response = self.post_item(url, part_number=' bp-001 ')
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, 'This part number already exists in your workshop.')
        self.assertEqual(self.snapshot(), before)

    def test_part_number_conflict_during_save_returns_the_bound_form(self):
        save = InventoryItemForm.save
        before = self.snapshot()

        def add_competing_part(form):
            InventoryItem.objects.create(workshop=self.workshop, part_name='Concurrent item', part_number=' sp-001 ')
            return save(form)

        for url in (self.add_url, self.edit_url):
            with self.subTest(url=url), patch.object(InventoryItemForm, 'save', add_competing_part):
                response = self.post_item(url)
                self.assertContains(response, 'This part number already exists in your workshop.')
                self.assertIn('part_number', response.context['form'].errors)
                self.assertContains(response, self.data['part_name'])
                self.assertEqual(self.snapshot(), before)

    def test_inventory_does_not_hide_an_unrelated_integrity_error(self):
        with patch.object(InventoryItemForm, 'save', side_effect=IntegrityError('Unexpected database error')):
            with self.assertRaisesMessage(IntegrityError, 'Unexpected database error'):
                self.post_item()

    def test_same_part_number_in_another_workshop_does_not_block_creation(self):
        response = self.post_item(part_number=self.foreign_item.part_number)
        self.assertRedirects(response, self.list_url)
        self.assertTrue(InventoryItem.objects.filter(workshop=self.workshop, part_number='PRIVATE').exists())

    def test_optional_target_stock_and_metadata_can_be_empty(self):
        response = self.post_item(category='', brand='', description='', target_stock='', storage_location='')
        self.assertRedirects(response, self.list_url)
        self.assertIsNone(InventoryItem.objects.get(part_number='SP-001').target_stock)

    def test_cross_workshop_edit_requests_return_404(self):
        url = reverse('inventory:edit', args=[self.foreign_item.pk])
        before = self.snapshot()
        for method in ('get', 'head'):
            self.assertEqual(getattr(self.client, method)(url).status_code, 404)
        self.assertEqual(self.post_item(url).status_code, 404)
        self.assertEqual(self.snapshot(), before)

    def test_nonexistent_item_returns_404(self):
        self.assertEqual(self.client.get(reverse('inventory:edit', args=[999999])).status_code, 404)

    def test_search_supports_all_four_fields_and_stays_inside_workshop(self):
        for query, expected in (
            ('oil', [self.item]), ('OF-001', [self.item]), ('filterco', [self.out_of_stock, self.item]),
            ('brakes', [self.in_stock]), ('Private Foreign', []), ('  Oil  ', [self.item]),
        ):
            with self.subTest(query=query):
                response = self.client.get(self.list_url, {'q': query, 'workshop': self.other_workshop.pk})
                self.assertEqual(list(response.context['items']), expected)
                self.assertNotContains(response, self.foreign_item.part_name)

    def test_stock_filters_observe_zero_and_reorder_thresholds(self):
        for status, expected in (
            ('all', [self.out_of_stock, self.in_stock, self.item]), ('in_stock', [self.in_stock]),
            ('low_stock', [self.item]), ('out_of_stock', [self.out_of_stock]),
        ):
            response = self.client.get(self.list_url, {'status': status})
            self.assertEqual(list(response.context['items']), expected)

    def test_category_brand_location_and_search_filters_can_be_combined(self):
        response = self.client.get(self.list_url, {'q': 'Oil', 'status': 'low_stock', 'category': 'Filters', 'brand': 'FilterCo', 'location': 'Shelf A'})
        self.assertEqual(list(response.context['items']), [self.item])

    def test_filter_options_never_expose_other_workshop_values(self):
        response = self.client.get(self.list_url)
        for value in ('Secret Category', 'Secret Brand', 'Secret Location'):
            self.assertNotContains(response, value)

    def test_recently_added_means_the_last_seven_days(self):
        InventoryItem.objects.filter(pk=self.item.pk).update(created_at=timezone.now() - timedelta(days=8))
        response = self.client.get(self.list_url, {'recent': '1'})
        self.assertEqual(list(response.context['items']), [self.out_of_stock, self.in_stock])

    def test_recent_filter_can_be_combined_with_stock_status(self):
        InventoryItem.objects.filter(pk=self.item.pk).update(created_at=timezone.now() - timedelta(days=8))
        response = self.client.get(self.list_url, {'recent': '1', 'status': 'low_stock'})
        self.assertEqual(list(response.context['items']), [])

    def test_sorting_by_name_quantity_and_price(self):
        for sort, expected in (
            ('part_name', [self.out_of_stock, self.in_stock, self.item]),
            ('quantity', [self.out_of_stock, self.item, self.in_stock]),
            ('-quantity', [self.in_stock, self.item, self.out_of_stock]),
            ('unit_price', [self.item, self.out_of_stock, self.in_stock]),
            ('-unit_price', [self.in_stock, self.out_of_stock, self.item]),
        ):
            self.assertEqual(list(self.client.get(self.list_url, {'sort': sort}).context['items']), expected)

    def test_invalid_filters_fail_closed_and_show_errors(self):
        for parameters in ({'q': 'x' * 256}, {'status': 'fast_moving'}, {'category': 'Secret Category'}, {'sort': 'workshop__owner'}):
            response = self.client.get(self.list_url, parameters)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context['filter_form'].errors)
            self.assertEqual(list(response.context['items']), [])
            self.assertEqual(self.client.get(self.export_url, parameters).status_code, 400)

    def test_pagination_has_ten_rows_and_preserves_every_active_filter(self):
        InventoryItem.objects.bulk_create([
            InventoryItem(workshop=self.workshop, part_name=f'Paged Part {index:02d}', part_number=f'PAGE-{index}', category='Filters', brand='FilterCo', storage_location='Shelf A', quantity=1, reorder_level=3)
            for index in range(21)
        ])
        parameters = {'q': 'Paged', 'status': 'low_stock', 'category': 'Filters', 'brand': 'FilterCo', 'location': 'Shelf A', 'recent': '1', 'sort': '-quantity'}
        first = self.client.get(self.list_url, parameters)
        second = self.client.get(self.list_url, {**parameters, 'page': 2})
        self.assertEqual(first.context['paginator'].count, 21)
        self.assertEqual(len(first.context['items']), 10)
        self.assertEqual(len(second.context['items']), 10)
        self.assertContains(first, 'page=2')
        for key, value in parameters.items():
            from urllib.parse import urlencode
            self.assertContains(first, urlencode({key: value}))

    def test_csv_export_contains_only_owned_items_with_exact_monetary_values(self):
        response = self.client.get(self.export_url)
        rows = list(csv.reader(StringIO(response.content.decode())))

        self.assertEqual(response['Content-Type'], 'text/csv; charset=utf-8')
        self.assertIn('attachment', response['Content-Disposition'])
        self.assertEqual(len(rows), 4)
        self.assertEqual(len(rows[0]), 10)
        self.assertEqual(rows[-1][0], 'Oil Filter')
        self.assertEqual(rows[-1][6:8], ['0.10', '0.30'])
        self.assertEqual(rows[-1][-1], 'Low Stock')
        self.assertNotIn(self.foreign_item.part_name, response.content.decode())
        self.assertIn('no-store', response['Cache-Control'])

    def test_csv_uses_the_same_combined_filters_and_sort_as_the_list(self):
        parameters = {'q': 'Filter', 'category': 'Filters', 'brand': 'FilterCo', 'location': 'Shelf A', 'status': 'low_stock', 'recent': '1', 'sort': '-unit_price'}
        response = self.client.get(self.export_url, parameters)
        rows = list(csv.reader(StringIO(response.content.decode())))
        self.assertEqual([row[1] for row in rows[1:]], ['OF-001'])

    def test_csv_exports_all_matching_pages_and_ignores_submitted_workshop(self):
        InventoryItem.objects.bulk_create([
            InventoryItem(workshop=self.workshop, part_name=f'Export Part {index}', part_number=f'EXPORT-{index}')
            for index in range(15)
        ])
        response = self.client.get(self.export_url, {'q': 'Export', 'page': 2, 'workshop': self.other_workshop.pk})
        self.assertEqual(len(list(csv.reader(StringIO(response.content.decode())))), 16)

    def test_csv_text_cells_cannot_inject_spreadsheet_formulas(self):
        InventoryItem.objects.filter(pk=self.item.pk).update(part_name='=1+1', part_number='+CODE', category='-CATEGORY', brand='@BRAND', storage_location='\t=1+1')
        rows = list(csv.reader(StringIO(self.client.get(self.export_url).content.decode())))
        dangerous_row = next(row for row in rows if row[1] == "'+CODE")
        for index in (0, 1, 2, 3, 8):
            self.assertTrue(dangerous_row[index].startswith("'"))
        self.item.refresh_from_db()
        self.assertEqual(self.item.part_name, '=1+1')

    def test_empty_csv_contains_only_the_header(self):
        response = self.client.get(self.export_url, {'q': 'No match'})
        self.assertEqual(len(list(csv.reader(StringIO(response.content.decode())))), 1)

    def test_anonymous_visitors_are_redirected_for_all_pages_and_export(self):
        self.client.logout()
        for url in (self.list_url, self.add_url, self.edit_url, self.export_url):
            for method in ('get', 'head', 'options'):
                self.assertRedirects(getattr(self.client, method)(url), f'{reverse("accounts:login")}?next={url}', fetch_redirect_response=False)

    def test_anonymous_posts_with_csrf_never_create_or_edit_items(self):
        self.client.logout()
        before = self.snapshot()
        for url in (self.add_url, self.edit_url):
            self.assertRedirects(self.post_item(url), f'{reverse("accounts:login")}?next={url}', fetch_redirect_response=False)
        self.assertEqual(self.snapshot(), before)

    def test_customer_reserved_and_unknown_roles_receive_403(self):
        before = self.snapshot()
        for role, user in self.roles.items():
            self.client.force_login(user)
            self.client.get(reverse('accounts:login'))
            for url in (self.list_url, self.add_url, self.edit_url, self.export_url):
                for method in ('get', 'head', 'options', 'post'):
                    with self.subTest(role=role, url=url, method=method):
                        response = getattr(self.client, method)(url, HTTP_X_CSRFTOKEN=self.token())
                        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.snapshot(), before)

    def test_django_staff_and_superuser_flags_do_not_bypass_role_checks(self):
        user = self.roles[User.Role.CUSTOMER]
        User.objects.filter(pk=user.pk).update(is_staff=True, is_superuser=True)
        self.client.force_login(user)
        for url in (self.list_url, self.add_url, self.edit_url, self.export_url):
            self.assertEqual(self.client.get(url).status_code, 403)

    def test_role_change_revokes_inventory_access(self):
        self.assertEqual(self.client.get(self.list_url).status_code, 200)
        User.objects.filter(pk=self.owner.pk).update(role=User.Role.TECHNICIAN)
        self.assertEqual(self.client.get(self.export_url).status_code, 403)
        self.assertEqual(self.post_item().status_code, 403)

    def test_other_admin_sees_their_inventory_without_our_records(self):
        self.client.force_login(self.other_owner)
        response = self.client.get(self.list_url)
        self.assertEqual(list(response.context['items']), [self.foreign_item])
        self.assertEqual(response.context['summary']['total_items'], 1)
        self.assertEqual(self.client.get(self.edit_url).status_code, 404)

    def test_unconfigured_admin_has_a_safe_state_including_export(self):
        self.client.force_login(self.unconfigured)
        before = self.snapshot()
        for url, status in ((self.list_url, 200), (self.add_url, 200), (self.export_url, 200), (self.edit_url, 404)):
            response = self.client.get(url)
            self.assertContains(response, 'Workshop not configured', status_code=status)
            self.assertNotContains(response, self.item.part_name, status_code=status)
            self.assertNotContains(response, 'name="part_name"', status_code=status)
        self.assertEqual(self.snapshot(), before)

    def test_unconfigured_admin_cannot_create_inventory_or_workshops(self):
        self.client.force_login(self.unconfigured)
        before = self.snapshot()
        counts = (User.objects.count(), Workshop.objects.count())
        self.assertContains(self.post_item(workshop=self.workshop.pk), 'Workshop not configured')
        self.assertEqual(self.post_item(self.edit_url).status_code, 404)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual((User.objects.count(), Workshop.objects.count()), counts)

    def test_get_head_options_and_export_never_modify_inventory(self):
        before = self.snapshot()
        for url in (self.list_url, self.add_url, self.edit_url, self.export_url):
            for method in ('get', 'head', 'options'):
                self.assertEqual(getattr(self.client, method)(url, {'quantity': 999}).status_code, 200)
        self.assertEqual(self.snapshot(), before)

    def test_no_delete_or_other_unrequested_write_methods_are_available(self):
        self.client.get(self.add_url)
        before = self.snapshot()
        for url, methods in (
            (self.list_url, ('post', 'put', 'patch', 'delete')), (self.export_url, ('post', 'put', 'patch', 'delete')),
            (self.add_url, ('put', 'patch', 'delete')), (self.edit_url, ('put', 'patch', 'delete')),
        ):
            for method in methods:
                self.assertEqual(getattr(self.client, method)(url, HTTP_X_CSRFTOKEN=self.token()).status_code, 405)
        self.assertEqual(self.client.get(f'/inventory/{self.item.pk}/delete/').status_code, 404)
        self.assertEqual(self.snapshot(), before)

    def test_add_and_edit_require_csrf_cookie_and_token(self):
        before = self.snapshot()
        for url in (self.add_url, self.edit_url):
            self.assertEqual(self.client.post(url, self.data).status_code, 403)
        self.client.get(self.add_url)
        for url in (self.add_url, self.edit_url):
            for token in (None, 'invalid-token'):
                data = self.data.copy()
                if token is not None:
                    data['csrfmiddlewaretoken'] = token
                self.assertEqual(self.client.post(url, data).status_code, 403)
            response = self.client.post(url, {**self.data, 'csrfmiddlewaretoken': self.token()}, HTTP_ORIGIN='https://attacker.example')
            self.assertEqual(response.status_code, 403)
        self.assertEqual(self.snapshot(), before)

    def test_item_text_and_search_are_escaped_in_html(self):
        InventoryItem.objects.filter(pk=self.item.pk).update(part_name='<script>alert(1)</script>')
        for url in (self.list_url, self.edit_url):
            response = self.client.get(url)
            self.assertContains(response, '&lt;script&gt;')
            self.assertNotContains(response, '<script>alert(1)</script>')
        response = self.client.get(self.list_url, {'q': '<script>alert(1)</script>'})
        self.assertNotContains(response, '<script>alert(1)</script>')

    def test_shared_layout_navigation_and_private_cache_headers_are_preserved(self):
        for url in (self.list_url, self.add_url, self.edit_url):
            response = self.client.get(url)
            self.assertTemplateUsed(response, 'base.html')
            self.assertTemplateUsed(response, 'components/sidebar.html')
            self.assertTemplateUsed(response, 'components/navbar.html')
            self.assertContains(response, 'css/workshopos.css')
            self.assertContains(response, 'css/inventory.css')
            self.assertContains(response, f'href="{self.list_url}" aria-current="page"')
            self.assertIn('no-store', response['Cache-Control'])

    def test_inventory_link_is_for_admin_navigation_only(self):
        self.assertContains(self.client.get(reverse('workshops:dashboard')), f'href="{self.list_url}"')
        self.client.force_login(self.roles[User.Role.CUSTOMER])
        self.assertNotContains(self.client.get(reverse('accounts:customer_welcome')), f'href="{self.list_url}"')
