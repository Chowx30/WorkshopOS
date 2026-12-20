import json
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth.models import AnonymousUser
from django.db import IntegrityError
from django.forms.models import model_to_dict
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from inventory.forms import InventoryEditForm, InventoryItemForm
from inventory.models import InventoryItem
from workshops.models import Workshop

from .inventory_tool_inputs import INVENTORY_TOOL_PARAMETERS, MAX_STOCK
from .models import ToolConfirmation
from .tools import TOOLS, confirm_tool, execute_tool


class InventoryToolTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username='inventory-tool-owner', role=User.Role.WORKSHOP_ADMIN)
        cls.other_owner = User.objects.create_user(username='inventory-tool-other', role=User.Role.WORKSHOP_ADMIN)
        cls.workshop = Workshop.objects.create(owner=cls.owner, name='Inventory Tool Workshop')
        cls.other_workshop = Workshop.objects.create(owner=cls.other_owner, name='Other Inventory Workshop')
        cls.low = InventoryItem.objects.create(
            workshop=cls.workshop, part_name='Oil Filter', part_number='OF-001', brand='Metro', category='Filters',
            quantity=15, reorder_level=15, target_stock=30, unit_price=Decimal('12.35'), storage_location='Rack A',
            description='Small filter',
        )
        cls.zero = InventoryItem.objects.create(
            workshop=cls.workshop, part_name='Air Filter', part_number='AF-001', brand='Metro', category='Filters',
            quantity=0, reorder_level=0, target_stock=0, unit_price=Decimal('9.99'), storage_location='Rack A',
        )
        cls.in_stock = InventoryItem.objects.create(
            workshop=cls.workshop, part_name='Brake Pad', part_number='BP-001', brand='Axle', category='Brakes',
            quantity=28, reorder_level=6, unit_price=Decimal('100.00'), storage_location='Rack B',
        )
        cls.foreign = InventoryItem.objects.create(
            workshop=cls.other_workshop, part_name='Private Filter', part_number='OF-001', brand='Metro', category='Filters',
            quantity=51, reorder_level=60, unit_price=Decimal('51.00'), storage_location='Private rack',
        )

    def setUp(self):
        self.create_arguments = {'part_name': 'Drive Belt', 'part_number': 'DB-019'}

    def run_tool(self, action, arguments):
        return execute_tool(self.owner, action, arguments)

    def approve(self, result, *, user=None, operation=None, approved=True):
        confirmation = result['confirmation']
        return confirm_tool(
            self.owner if user is None else user, confirmation['id'],
            confirmation['operation'] if operation is None else operation, approved=approved,
        )

    def adjust(self, direction='increase', quantity=5, **selector):
        return self.run_tool('adjust_inventory_stock', {**(selector or {'item_id': self.low.pk}), 'direction': direction, 'quantity': quantity})

    def manual_post(self, **changes):
        self.client.force_login(self.owner)
        fields = model_to_dict(self.low, fields=InventoryItemForm.Meta.fields)
        fields = {name: '' if value is None else value for name, value in fields.items()}
        fields.update({'revision': InventoryEditForm(instance=self.low).initial['revision'], **changes})
        return self.client.post(reverse('inventory:edit', args=[self.low.pk]), fields)

    def test_all_eight_tools_have_input_schemas_and_confirmation_is_separate(self):
        self.assertEqual(len([name for name in TOOLS if name in INVENTORY_TOOL_PARAMETERS]), 8)
        self.assertEqual(len(INVENTORY_TOOL_PARAMETERS), 8)
        self.assertNotIn('confirm_tool', TOOLS)
        for action, schema in INVENTORY_TOOL_PARAMETERS.items():
            with self.subTest(action=action):
                self.assertEqual(TOOLS[action].parameters, schema)
                self.assertFalse(schema['additionalProperties'])
                json.dumps(schema)
        changes = TOOLS['update_inventory_item'].parameters['properties']['changes']
        self.assertFalse(changes['additionalProperties'])
        self.assertNotIn('quantity', changes['properties'])

    def test_search_filters_by_actual_fields_and_stock_status(self):
        for filters, expected in (
            ({'item_id': self.low.pk}, [self.low.pk]),
            ({'part_number': ' of-001 '}, [self.low.pk]),
            ({'query': str(self.low.pk)}, None),
            ({'query': 'rack b'}, [self.in_stock.pk]),
            ({'part_name': 'oil'}, [self.low.pk]),
            ({'category': 'filters', 'brand': 'metro', 'storage_location': 'rack a', 'stock_status': 'low_stock'}, [self.low.pk]),
            ({'stock_status': 'out_of_stock'}, [self.zero.pk]),
            ({'stock_status': 'in_stock'}, [self.in_stock.pk]),
            ({'query': 'absent'}, []),
        ):
            with self.subTest(filters=filters):
                result = self.run_tool('search_inventory', filters)
                self.assertTrue(result['success'])
                self.assertFalse(result['confirmation_required'])
                ids = [item['id'] for item in result['data']['matches']]
                if expected is None:
                    self.assertIn(self.low.pk, ids)
                else:
                    self.assertEqual(ids, expected)
                self.assertNotIn(self.foreign.pk, ids)
        self.assertFalse(ToolConfirmation.objects.exists())

    def test_search_and_selector_options_are_bounded_and_ambiguous(self):
        InventoryItem.objects.bulk_create([
            InventoryItem(workshop=self.workshop, part_name=f'Filter {index:02d}', part_number=f'BOUND-{index}')
            for index in range(25)
        ])
        with self.assertNumQueries(3):
            result = self.run_tool('search_inventory', {'query': 'filter'})
        self.assertEqual(len(result['data']['matches']), 20)
        self.assertTrue(result['data']['has_more'])
        self.assertEqual(len(result['ambiguous_matches']), 20)
        for action, extra in (
            ('get_inventory_item', {}), ('update_inventory_item', {'changes': {'brand': 'Different'}}),
            ('adjust_inventory_stock', {'direction': 'increase', 'quantity': 1}),
        ):
            with self.subTest(action=action):
                result = self.run_tool(action, {'query': 'filter', **extra})
                self.assertEqual(result['code'], 'ambiguous')
                self.assertEqual(len(result['ambiguous_matches']), 20)
                self.assertIsNone(result['confirmation'])
        self.assertFalse(ToolConfirmation.objects.exists())

    def test_details_report_actual_fields_and_exact_bdt_amounts(self):
        for selector in ({'item_id': self.low.pk}, {'part_number': ' of-001 '}, {'query': 'oil filter'}):
            with self.subTest(selector=selector):
                result = self.run_tool('get_inventory_item', selector)
                item = result['data']['item']
                for field in ('part_name', 'part_number', 'brand', 'category', 'description', 'quantity',
                              'reorder_level', 'target_stock', 'storage_location', 'stock_status', 'stock_status_code'):
                    self.assertEqual(item[field], getattr(self.low, field))
                self.assertEqual((item['unit_price'], item['currency']), ('12.35', 'BDT'))
                self.assertNotIn('workshop_id', item)
                self.assertEqual(json.loads(json.dumps(result)), result)

    def test_workshop_counts_distinguish_items_units_and_stock_states(self):
        result = self.run_tool('count_inventory', {})
        self.assertEqual(result['data']['counts'], {'total_items': 3, 'total_units': 43, 'in_stock': 1, 'low_stock': 1, 'out_of_stock': 1})
        for action, expected in (('get_low_stock_items', self.low.pk), ('get_out_of_stock_items', self.zero.pk)):
            with self.subTest(action=action):
                rows = self.run_tool(action, {})['data']['matches']
                self.assertEqual([row['id'] for row in rows], [expected])
        self.assertFalse(ToolConfirmation.objects.exists())

    def test_empty_inventory_has_zero_counts_and_no_alerts(self):
        actor = User.objects.create_user(username='inventory-tool-empty', role=User.Role.WORKSHOP_ADMIN)
        Workshop.objects.create(owner=actor, name='Empty Inventory')
        self.assertEqual(execute_tool(actor, 'count_inventory', {})['data']['counts'], {
            'total_items': 0, 'total_units': 0, 'in_stock': 0, 'low_stock': 0, 'out_of_stock': 0,
        })
        for action in ('search_inventory', 'get_low_stock_items', 'get_out_of_stock_items'):
            self.assertEqual(execute_tool(actor, action, {})['data'], {'matches': [], 'has_more': False})

    def test_create_waits_for_approval_and_keeps_exact_decimal_price(self):
        arguments = {**self.create_arguments, 'part_number': ' DB-019 ', 'quantity': 5, 'reorder_level': 3,
                     'target_stock': 8, 'unit_price': '9999999999.99', 'storage_location': 'Rack C'}
        preview = self.run_tool('create_inventory_item', arguments)
        self.assertTrue(preview['confirmation_required'])
        self.assertFalse(preview['success'])
        self.assertEqual(preview['data']['preview']['item']['unit_price'], '9999999999.99')
        self.assertEqual(self.workshop.inventory_items.count(), 3)
        self.assertEqual(self.approve(preview, approved=False)['code'], 'approval_required')
        result = self.approve(preview)
        record = result['data']['item']
        self.assertTrue(result['success'])
        self.assertEqual((record['unit_price'], record['currency'], record['quantity']), ('9999999999.99', 'BDT', 5))
        item = self.workshop.inventory_items.get(pk=record['id'])
        self.assertEqual((item.part_number, item.unit_price, item.storage_location), ('DB-019', Decimal('9999999999.99'), 'Rack C'))
        self.assertEqual(self.approve(preview)['code'], 'confirmation_used')
        self.assertEqual(self.workshop.inventory_items.count(), 4)

    def test_create_enforces_required_fields_and_reuses_model_defaults(self):
        self.assertEqual(set(self.run_tool('create_inventory_item', {})['missing_fields']), {'part_name', 'part_number'})
        self.assertEqual(self.run_tool('create_inventory_item', {**self.create_arguments, 'part_name': ' '})['missing_fields'], ['part_name'])
        preview = self.run_tool('create_inventory_item', self.create_arguments)
        item = self.approve(preview)['data']['item']
        self.assertEqual((item['quantity'], item['reorder_level'], item['unit_price']), (0, 0, '0.00'))
        self.assertIsNone(item['target_stock'])

    def test_invalid_stock_counters_and_prices_cannot_prepare_writes(self):
        for field, value in (('quantity', -1), ('quantity', True), ('quantity', 1.5), ('quantity', MAX_STOCK + 1),
                             ('reorder_level', -1), ('target_stock', -1), ('unit_price', 10.5), ('unit_price', '-1.00'),
                             ('unit_price', '1.001'), ('unit_price', 'NaN'), ('unit_price', '10000000000.00')):
            with self.subTest(field=field, value=value):
                result = self.run_tool('create_inventory_item', {**self.create_arguments, field: value})
                self.assertEqual(result['code'], 'invalid_input')
                self.assertIn(field, result['field_errors'])
        self.assertFalse(ToolConfirmation.objects.exists())

    def test_normalized_duplicate_check_is_workshop_scoped(self):
        result = self.run_tool('create_inventory_item', {**self.create_arguments, 'part_number': ' OF-001 '})
        self.assertEqual(result['code'], 'duplicate_part_number')
        self.assertEqual(result['data']['existing_item']['id'], self.low.pk)
        self.assertFalse(ToolConfirmation.objects.exists())
        preview = execute_tool(self.other_owner, 'create_inventory_item', {**self.create_arguments, 'part_number': ' BP-001 '})
        self.assertTrue(self.approve(preview, user=self.other_owner)['success'])
        self.assertEqual(self.workshop.inventory_items.count(), 3)

    def test_create_rechecks_duplicate_part_numbers_after_preview(self):
        preview = self.run_tool('create_inventory_item', self.create_arguments)
        InventoryItem.objects.create(workshop=self.workshop, part_name='Later part', part_number=' db-019 ')
        self.assertEqual(self.approve(preview)['code'], 'duplicate_part_number')
        self.assertEqual(self.approve(preview)['code'], 'confirmation_used')
        self.assertEqual(self.workshop.inventory_items.count(), 4)

    def test_insert_and_update_handle_real_database_unique_errors(self):
        save = InventoryItem.save

        def concurrent_save(item, *args, **kwargs):
            InventoryItem.objects.bulk_create([
                InventoryItem(workshop=self.workshop, part_name='Concurrent part', part_number=f' {item.part_number.lower()} '),
            ])
            return save(item, *args, **kwargs)

        for action, arguments in (
            ('create_inventory_item', self.create_arguments),
            ('update_inventory_item', {'item_id': self.low.pk, 'changes': {'part_number': 'ALT-019'}}),
        ):
            with self.subTest(action=action):
                preview = self.run_tool(action, arguments)
                with patch.object(InventoryItem, 'save', concurrent_save):
                    result = self.approve(preview)
                self.assertEqual(result['code'], 'duplicate_part_number')
                self.assertIn('part_number', result['field_errors'])
                self.assertEqual(self.workshop.inventory_items.count(), 3)
        self.low.refresh_from_db()
        self.assertEqual(self.low.part_number, 'OF-001')

    def test_update_only_writes_approved_metadata_and_preserves_unrelated_changes(self):
        preview = self.run_tool('update_inventory_item', {'part_number': ' of-001 ', 'changes': {
            'part_name': ' Updated filter ', 'unit_price': '2.05', 'reorder_level': 2, 'target_stock': None,
        }})
        self.assertEqual(preview['data']['preview']['before']['unit_price'], '12.35')
        self.assertEqual(preview['data']['preview']['changes']['unit_price'], '2.05')
        self.low.quantity = 17
        self.low.description = ' Unrelated edit '
        self.low.save(update_fields={'quantity', 'description'})
        self.assertTrue(self.approve(preview)['success'])
        self.low.refresh_from_db()
        self.assertEqual((self.low.part_name, self.low.unit_price, self.low.target_stock), ('Updated filter', Decimal('2.05'), None))
        self.assertEqual((self.low.quantity, self.low.description, self.low.workshop), (17, ' Unrelated edit ', self.workshop))

    def test_update_rejects_forbidden_fields_and_conflicting_metadata_changes(self):
        for field in ('quantity', 'workshop', 'workshop_id', 'id', 'created_at', 'updated_at'):
            with self.subTest(field=field):
                result = self.run_tool('update_inventory_item', {'item_id': self.low.pk, 'changes': {field: 1}})
                self.assertEqual(result['code'], 'invalid_input')
        result = self.run_tool('update_inventory_item', {'item_id': self.low.pk, 'changes': {'part_number': ' bp-001 '}})
        self.assertEqual(result['code'], 'duplicate_part_number')
        preview = self.run_tool('update_inventory_item', {'item_id': self.low.pk, 'changes': {'brand': 'Approved brand'}})
        self.low.brand = 'Newer brand'
        self.low.save(update_fields={'brand'})
        self.assertEqual(self.approve(preview)['code'], 'stale_confirmation')
        self.low.refresh_from_db()
        self.assertEqual(self.low.brand, 'Newer brand')

    def test_increase_and_decrease_preview_real_stock_states_and_write_only_quantity(self):
        for direction, amount, before, proposed, status in (
            ('increase', 20, 15, 35, 'in_stock'), ('decrease', 20, 35, 15, 'low_stock'),
            ('decrease', 15, 15, 0, 'out_of_stock'),
        ):
            with self.subTest(direction=direction, amount=amount):
                preview = self.adjust(direction, amount)
                self.assertEqual(preview['data']['preview'], {
                    'item_id': self.low.pk, 'part_name': self.low.part_name, 'part_number': self.low.part_number,
                    'current_stock': before, 'direction': direction, 'adjustment_quantity': amount,
                    'proposed_stock': proposed, 'resulting_stock_status_code': status,
                    'resulting_stock_status': dict(in_stock='In Stock', low_stock='Low Stock', out_of_stock='Out of Stock')[status],
                })
                self.low.refresh_from_db()
                self.assertEqual(self.low.quantity, before)
                self.low.storage_location = 'New rack'
                self.low.save(update_fields={'storage_location'})
                result = self.approve(preview)
                self.assertTrue(result['success'])
                self.assertEqual(result['data']['item']['quantity'], proposed)
                self.assertEqual(result['data']['item']['storage_location'], 'New rack')
                self.assertEqual(result['data']['item']['unit_price'], '12.35')
                self.assertEqual(self.approve(preview)['code'], 'confirmation_used')

    def test_stock_bounds_and_direction_are_validated_before_confirmation(self):
        self.assertEqual(self.adjust('decrease', 16)['code'], 'insufficient_stock')
        for quantity in (0, -1, 1.5, True, MAX_STOCK + 1):
            with self.subTest(quantity=quantity):
                self.assertEqual(self.adjust('increase', quantity)['code'], 'invalid_input')
        self.assertEqual(self.adjust('increase', MAX_STOCK)['code'], 'invalid_input')
        self.assertEqual(self.adjust('set', 1)['code'], 'invalid_input')
        self.assertFalse(ToolConfirmation.objects.exists())

    def test_intervening_manual_stock_edit_invalidates_an_ai_preview(self):
        preview = self.adjust()
        response = self.manual_post(quantity=25)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.approve(preview)['code'], 'stale_confirmation')
        self.low.refresh_from_db()
        self.assertEqual(self.low.quantity, 25)

    def test_stale_manual_metadata_edit_preserves_an_ai_stock_change(self):
        self.client.force_login(self.owner)
        page = self.client.get(reverse('inventory:edit', args=[self.low.pk]))
        self.assertContains(page, 'name="initial-quantity" value="15"')
        self.assertTrue(self.approve(self.adjust(quantity=20))['success'])
        response = self.manual_post(part_name='Renamed filter')
        self.assertEqual(response.status_code, 302)
        self.low.refresh_from_db()
        self.assertEqual((self.low.quantity, self.low.part_name), (35, 'Renamed filter'))

    def test_stale_manual_quantity_edit_cannot_overwrite_an_ai_stock_change(self):
        self.assertTrue(self.approve(self.adjust(quantity=20))['success'])
        response = self.manual_post(quantity=25)
        self.assertContains(response, 'Stock changed since you opened this item')
        self.low.refresh_from_db()
        self.assertEqual(self.low.quantity, 35)

    def test_changed_reorder_level_requires_a_fresh_stock_preview(self):
        preview = self.adjust(quantity=5)
        self.low.reorder_level = 30
        self.low.save(update_fields={'reorder_level'})
        self.assertEqual(self.approve(preview)['code'], 'stale_confirmation')
        self.low.refresh_from_db()
        self.assertEqual(self.low.quantity, 15)

    def test_renumbering_requires_fresh_edit_and_stock_previews(self):
        edit = self.run_tool('update_inventory_item', {'item_id': self.low.pk, 'changes': {'brand': 'New brand'}})
        adjustment = self.adjust()
        self.low.part_number = 'RENAMED-001'
        self.low.save(update_fields={'part_number'})
        for preview in (edit, adjustment):
            self.assertEqual(self.approve(preview)['code'], 'stale_confirmation')
        self.low.refresh_from_db()
        self.assertEqual((self.low.quantity, self.low.brand), (15, 'Metro'))

    def test_approval_binding_and_expiration(self):
        preview = self.adjust()
        operation = deepcopy(preview['confirmation']['operation'])
        operation['quantity'] = 99
        self.assertEqual(self.approve(preview, operation=operation)['code'], 'confirmation_mismatch')
        self.assertEqual(self.approve(preview, user=self.other_owner)['code'], 'invalid_confirmation')
        ToolConfirmation.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.approve(preview)['code'], 'confirmation_expired')
        self.low.refresh_from_db()
        self.assertEqual(self.low.quantity, 15)

    def test_failed_confirmation_consumption_rolls_back_stock_and_can_be_retried(self):
        preview = self.adjust()
        with (patch.object(ToolConfirmation, 'save', side_effect=IntegrityError('Isolated stock failure')),
              self.assertLogs('assistant.tools', level='WARNING')):
            result = self.approve(preview)
        self.assertEqual(result['code'], 'database_error')
        self.assertFalse(result['success'])
        self.low.refresh_from_db()
        self.assertEqual(self.low.quantity, 15)
        self.assertIsNone(ToolConfirmation.objects.get().consumed_at)
        self.assertTrue(self.approve(preview)['success'])

    def test_unrelated_integrity_errors_are_not_reported_as_part_number_conflicts(self):
        preview = self.run_tool('create_inventory_item', self.create_arguments)
        with (patch.object(InventoryItem, 'save', side_effect=IntegrityError('Unrelated isolated failure')),
              self.assertLogs('assistant.tools', level='WARNING')):
            result = self.approve(preview)
        self.assertEqual(result['code'], 'database_error')
        self.assertIsNone(ToolConfirmation.objects.get().consumed_at)

    def test_cross_workshop_ids_and_authority_inputs_are_rejected(self):
        for action, arguments in (
            ('get_inventory_item', {}), ('update_inventory_item', {'changes': {'brand': 'Changed'}}),
            ('adjust_inventory_stock', {'direction': 'increase', 'quantity': 1}),
        ):
            self.assertEqual(self.run_tool(action, {**arguments, 'item_id': self.foreign.pk})['code'], 'not_found')
        result = self.run_tool('search_inventory', {'workshop_id': self.other_workshop.pk})
        self.assertEqual(result['code'], 'invalid_input')
        self.assertFalse(ToolConfirmation.objects.exists())
        self.foreign.refresh_from_db()
        self.assertEqual(self.foreign.quantity, 51)

    def test_only_authenticated_workshop_owners_can_use_inventory_tools(self):
        customer = User.objects.create_user(username='inventory-tool-customer')
        reserved = User.objects.create_user(username='inventory-tool-reserved', role=User.Role.INVENTORY_BILLING, is_staff=True)
        for actor in (AnonymousUser(), customer, reserved):
            for action in INVENTORY_TOOL_PARAMETERS:
                with self.subTest(actor=actor, action=action):
                    self.assertEqual(execute_tool(actor, action, {})['code'], 'forbidden')
        self.assertFalse(ToolConfirmation.objects.exists())
