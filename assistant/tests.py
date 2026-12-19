import json
from copy import deepcopy
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import AnonymousUser
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone
from django.utils.functional import SimpleLazyObject

from accounts.models import User
from customers.models import WorkshopCustomer
from workshops.models import Workshop

from .models import ToolConfirmation
from .tools import LEGACY_TOOLS, confirm_tool, execute_tool


class CustomerToolTests(TestCase):
    new_customer = {'full_name': 'Samir Hossain', 'phone': '01712345670'}

    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username='tool-owner', role=User.Role.WORKSHOP_ADMIN)
        cls.other_owner = User.objects.create_user(username='other-tool-owner', role=User.Role.WORKSHOP_ADMIN)
        cls.account = User.objects.create_user(username='tool-customer-account')
        cls.workshop = Workshop.objects.create(owner=cls.owner, name='Tool Workshop')
        cls.other_workshop = Workshop.objects.create(owner=cls.other_owner, name='Other Tool Workshop')
        cls.customer = WorkshopCustomer.objects.create(
            workshop=cls.workshop, full_name='Nadia Rahman', phone='+880 (1712) 345-678', email='nadia@example.com',
            address='Service Lane', city='Dhaka', notes='Call first.', account=cls.account,
        )
        cls.second_customer = WorkshopCustomer.objects.create(
            workshop=cls.workshop, full_name='Nadia Hasan', phone='01712345679',
        )
        cls.foreign = WorkshopCustomer.objects.create(
            workshop=cls.other_workshop, full_name='Nadia Private', phone='01712345680', notes='Other workshop data.',
        )

    def run_tool(self, action, arguments):
        return execute_tool(self.owner, action, arguments)

    def approve(self, result, *, operation=None, user=None, approved=True):
        confirmation = result['confirmation']
        return confirm_tool(
            self.owner if user is None else user, confirmation['id'],
            confirmation['operation'] if operation is None else operation, approved=approved,
        )

    def test_legacy_tools_are_preserved_and_dangerous_actions_are_unavailable(self):
        self.assertEqual(set(LEGACY_TOOLS), {
            'search_customers', 'get_customer_details', 'count_customers', 'create_customer', 'update_customer',
            'search_vehicles', 'search_job_cards', 'get_job_card_details', 'count_job_cards',
            'create_job_card', 'update_job_card', 'update_job_status',
            'search_inventory', 'get_inventory_item', 'count_inventory', 'get_low_stock_items',
            'get_out_of_stock_items', 'create_inventory_item', 'update_inventory_item', 'adjust_inventory_stock',
        })
        for action in ('confirm_tool', 'delete_customer', 'delete_job_card', 'delete_inventory_item', 'run_sql', 'unknown'):
            self.assertEqual(self.run_tool(action, {})['code'], 'unknown_tool')

    def test_search_matches_name_email_phone_and_id_in_the_owned_workshop(self):
        for arguments in (
            {'query': ' rahman '}, {'query': 'NADIA@EXAMPLE.COM'}, {'query': '8801712345678'},
            {'query': '+880 (1712) 345-678'}, {'customer_id': self.customer.pk},
        ):
            with self.subTest(arguments=arguments):
                result = self.run_tool('search_customers', arguments)
                self.assertTrue(result['success'])
                self.assertEqual([option['id'] for option in result['data']['matches']], [self.customer.pk])
                self.assertFalse(result['confirmation_required'])
        result = self.run_tool('search_customers', {'query': str(self.customer.pk)})
        self.assertIn(self.customer.pk, [option['id'] for option in result['data']['matches']])
        result = self.run_tool('search_customers', {'query': 'Nadia'})
        self.assertEqual({option['id'] for option in result['ambiguous_matches']}, {self.customer.pk, self.second_customer.pk})
        self.assertNotIn('Nadia Private', json.dumps(result))
        self.assertNotIn('account_id', json.dumps(result))

    def test_no_match_and_bounded_ambiguous_results(self):
        self.assertEqual(self.run_tool('search_customers', {'query': 'Nobody'})['data'], {'matches': [], 'has_more': False})
        WorkshopCustomer.objects.bulk_create([
            WorkshopCustomer(workshop=self.workshop, full_name=f'Common Name {index:02d}', phone='01712345699')
            for index in range(25)
        ])
        result = self.run_tool('search_customers', {'query': 'Common Name'})
        self.assertEqual(len(result['data']['matches']), 20)
        self.assertTrue(result['data']['has_more'])
        self.assertEqual(len(result['ambiguous_matches']), 20)

    def test_count_uses_only_the_authenticated_owners_workshop(self):
        result = execute_tool(SimpleLazyObject(lambda: self.owner), 'count_customers', {})
        self.assertTrue(result['success'])
        self.assertEqual(result['data'], {'count': 2})
        self.assertEqual(execute_tool(self.other_owner, 'count_customers', {})['data'], {'count': 1})
        self.assertEqual(self.run_tool('count_customers', {'workshop_id': self.other_workshop.pk})['code'], 'invalid_input')

    def test_get_details_allowlists_fields_and_hides_cross_workshop_ids(self):
        result = self.run_tool('get_customer_details', {'customer_id': self.customer.pk})
        record = result['data']['customer']
        self.assertEqual((record['full_name'], record['notes']), (self.customer.full_name, self.customer.notes))
        self.assertEqual(record['created_at'], self.customer.created_at.isoformat())
        self.assertNotIn('account', record)
        self.assertNotIn('account_id', record)
        self.assertNotIn('workshop_id', record)
        for customer_id in (self.foreign.pk, self.foreign.pk + 500):
            denied = self.run_tool('get_customer_details', {'customer_id': customer_id})
            self.assertEqual(denied['code'], 'not_found')
            self.assertEqual(denied['data'], {})

    def test_ambiguous_details_and_updates_return_options_without_a_preview(self):
        for action, arguments in (
            ('get_customer_details', {'query': 'Nadia'}),
            ('update_customer', {'query': 'Nadia', 'changes': {'notes': 'New note.'}}),
        ):
            with self.subTest(action=action):
                result = self.run_tool(action, arguments)
                self.assertEqual(result['code'], 'ambiguous')
                self.assertFalse(result['success'])
                self.assertFalse(result['confirmation_required'])
                self.assertEqual({record['id'] for record in result['ambiguous_matches']}, {self.customer.pk, self.second_customer.pk})
        self.assertFalse(ToolConfirmation.objects.exists())

    def test_invalid_selectors_and_untrusted_arguments_are_rejected(self):
        for action, arguments in (
            ('search_customers', {}), ('search_customers', {'query': 'x' * 256}),
            ('search_customers', {'query': 123}), ('search_customers', {'query': '\ud800'}),
            ('get_customer_details', {'customer_id': True}),
            ('get_customer_details', {'customer_id': 1 << 63}), ('get_customer_details', {'customer_id': -1}),
            ('get_customer_details', {'customer_id': self.customer.pk, 'query': 'Nadia'}),
            ('update_customer', {'customer_id': self.customer.pk, 'changes': {'workshop_id': self.other_workshop.pk}}),
            ('update_customer', {'customer_id': self.customer.pk, 'changes': {'account': self.account.pk}}),
            ('update_customer', {'customer_id': self.customer.pk, 'changes': {'updated_at': '2026-01-01'}}),
            ('create_customer', {**self.new_customer, 'user_id': self.other_owner.pk}),
            ('create_customer', {**self.new_customer, 'approved': True}),
            ('create_customer', {**self.new_customer, 'workshop': self.other_workshop.pk}),
        ):
            with self.subTest(action=action, arguments=arguments):
                self.assertFalse(self.run_tool(action, arguments)['success'])
        self.assertFalse(ToolConfirmation.objects.exists())

    def test_create_reports_missing_and_invalid_model_fields_without_inventing_values(self):
        result = self.run_tool('create_customer', {'full_name': '  '})
        self.assertEqual(result['code'], 'missing_fields')
        self.assertEqual(set(result['missing_fields']), {'full_name', 'phone'})
        result = self.run_tool('create_customer', {**self.new_customer, 'preferred_contact_method': 'email'})
        self.assertEqual(result['missing_fields'], ['email'])
        for values, field in (({'phone': 'not a phone'}, 'phone'), ({'email': 'bad-email'}, 'email'),
                              ({'preferred_contact_method': 'fax'}, 'preferred_contact_method'), ({'notes': 3}, 'notes')):
            with self.subTest(field=field):
                result = self.run_tool('create_customer', {**self.new_customer, **values})
                self.assertEqual(result['code'], 'invalid_input')
                self.assertIn(field, result['field_errors'])
        self.assertFalse(ToolConfirmation.objects.exists())
        self.assertEqual(self.workshop.customers.count(), 2)

    def test_create_previews_then_approval_creates_one_unlinked_customer(self):
        preview = self.run_tool('create_customer', {**self.new_customer, 'full_name': ' Samir Hossain ', 'city': ' Dhaka '})
        self.assertEqual(preview['code'], 'confirmation_required')
        self.assertTrue(preview['confirmation_required'])
        self.assertFalse(preview['success'])
        self.assertEqual(preview['data']['preview']['fields']['full_name'], 'Samir Hossain')
        self.assertEqual(self.workshop.customers.count(), 2)
        self.assertIsNone(ToolConfirmation.objects.get().consumed_at)
        json.dumps(preview)

        result = self.approve(preview)
        self.assertTrue(result['success'])
        self.assertEqual(result['action'], 'create_customer')
        json.dumps(result)
        new = WorkshopCustomer.objects.get(pk=result['data']['customer']['id'])
        self.assertEqual((new.workshop, new.full_name, new.phone, new.city), (self.workshop, 'Samir Hossain', self.new_customer['phone'], 'Dhaka'))
        self.assertIsNone(new.account_id)
        self.assertEqual((new.email, new.notes), ('', ''))
        self.assertIsNotNone(ToolConfirmation.objects.get().consumed_at)
        self.assertEqual(self.approve(preview)['code'], 'confirmation_used')
        self.assertEqual(self.workshop.customers.count(), 3)

    def test_approval_requires_boolean_true_and_exact_validated_operation(self):
        preview = self.run_tool('create_customer', self.new_customer)
        confirmation = preview['confirmation']
        for choice in (False, 'true', 1):
            self.assertEqual(self.approve(preview, approved=choice)['code'], 'approval_required')
        self.assertEqual(confirm_tool(self.owner, 'invalid-token', confirmation['operation'], approved=True)['code'], 'invalid_confirmation')
        tampered = deepcopy(confirmation['operation'])
        tampered['fields']['notes'] = 'Different from the preview.'
        self.assertEqual(self.approve(preview, operation=tampered)['code'], 'confirmation_mismatch')
        self.assertIsNone(ToolConfirmation.objects.get().consumed_at)
        self.assertEqual(self.workshop.customers.count(), 2)
        self.assertTrue(self.approve(preview)['success'])

    def test_confirmation_cannot_be_reused_by_a_different_owner_or_workshop(self):
        preview = self.run_tool('create_customer', self.new_customer)
        self.assertEqual(self.approve(preview, user=self.other_owner)['code'], 'invalid_confirmation')
        replacement = User.objects.create_user(username='new-tool-owner', role=User.Role.WORKSHOP_ADMIN)
        self.workshop.owner = replacement
        self.workshop.save(update_fields={'owner'})
        Workshop.objects.create(owner=self.owner, name='Replacement Workshop')
        self.assertEqual(self.approve(preview)['code'], 'invalid_confirmation')
        self.assertEqual(self.approve(preview, user=replacement)['code'], 'invalid_confirmation')
        self.assertEqual(WorkshopCustomer.objects.count(), 3)
        self.assertIsNone(ToolConfirmation.objects.get().consumed_at)

    def test_expired_confirmation_cannot_execute(self):
        preview = self.run_tool('create_customer', self.new_customer)
        ToolConfirmation.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.approve(preview)['code'], 'confirmation_expired')
        self.assertEqual(self.workshop.customers.count(), 2)

    def test_create_flags_duplicate_name_phone_and_email_and_never_merges(self):
        for overrides in (
            {'full_name': self.customer.full_name.upper()}, {'phone': '8801712345678'}, {'email': self.customer.email.upper()},
        ):
            with self.subTest(overrides=overrides):
                result = self.run_tool('create_customer', {**self.new_customer, **overrides})
                self.assertEqual(result['code'], 'possible_duplicate')
                self.assertEqual([option['id'] for option in result['ambiguous_matches']], [self.customer.pk])
        self.assertFalse(ToolConfirmation.objects.exists())
        result = self.run_tool('create_customer', {'full_name': self.foreign.full_name, 'phone': self.foreign.phone})
        self.assertTrue(result['confirmation_required'])
        self.assertTrue(self.approve(result)['success'])
        self.assertEqual(self.other_workshop.customers.count(), 1)

    def test_distinct_previews_cannot_create_the_same_customer_twice(self):
        first = self.run_tool('create_customer', self.new_customer)
        second = self.run_tool('create_customer', self.new_customer)
        self.assertNotEqual(first['confirmation']['id'], second['confirmation']['id'])
        self.assertTrue(self.approve(first)['success'])
        self.assertEqual(self.approve(second)['code'], 'possible_duplicate')
        self.assertEqual(self.approve(second)['code'], 'confirmation_used')
        self.assertEqual(self.workshop.customers.count(), 3)

    def test_update_only_writes_approved_fields_and_preserves_other_edits(self):
        result = self.run_tool('update_customer', {'customer_id': self.customer.pk, 'changes': {'notes': '  New note.  '}})
        self.assertEqual(result['data']['preview']['changes'], {'notes': 'New note.'})
        self.assertEqual(result['data']['preview']['before'], {'notes': 'Call first.'})
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.notes, 'Call first.')
        self.customer.city = ' Gazipur '
        self.customer.save(update_fields={'city'})

        self.assertTrue(self.approve(result)['success'])
        self.customer.refresh_from_db()
        self.assertEqual((self.customer.notes, self.customer.city, self.customer.address), ('New note.', ' Gazipur ', 'Service Lane'))
        self.assertEqual((self.customer.workshop, self.customer.account), (self.workshop, self.account))
        self.assertEqual(self.customer.phone, '+880 (1712) 345-678')
        self.assertEqual(self.approve(result)['code'], 'confirmation_used')

    def test_update_rejects_invalid_changes_and_foreign_records(self):
        result = self.run_tool('update_customer', {'customer_id': self.foreign.pk, 'changes': {'notes': 'Private'}})
        self.assertEqual(result['code'], 'not_found')
        for changes, code in (({}, 'missing_fields'), ({'notes': self.customer.notes}, 'no_changes'),
                              ({'phone': ''}, 'missing_fields'), ({'email': 'invalid'}, 'invalid_input')):
            with self.subTest(changes=changes):
                result = self.run_tool('update_customer', {'customer_id': self.customer.pk, 'changes': changes})
                self.assertEqual(result['code'], code)
        self.assertFalse(ToolConfirmation.objects.exists())

    def test_same_field_change_after_preview_rejects_stale_update(self):
        preview = self.run_tool('update_customer', {'customer_id': self.customer.pk, 'changes': {'notes': 'Approved note'}})
        WorkshopCustomer.objects.filter(pk=self.customer.pk).update(notes='A later note')
        self.assertEqual(self.approve(preview)['code'], 'stale_confirmation')
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.notes, 'A later note')

    def test_update_revalidates_contact_preferences_against_current_fields(self):
        preview = self.run_tool('update_customer', {'customer_id': self.customer.pk, 'changes': {'preferred_contact_method': 'email'}})
        self.assertTrue(preview['confirmation_required'])
        WorkshopCustomer.objects.filter(pk=self.customer.pk).update(email='')
        result = self.approve(preview)
        self.assertEqual(result['missing_fields'], ['email'])
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.preferred_contact_method, '')

    def test_update_checks_new_identifiers_without_blocking_legacy_duplicates(self):
        result = self.run_tool('update_customer', {'customer_id': self.second_customer.pk, 'changes': {'phone': '8801712345678'}})
        self.assertEqual(result['code'], 'possible_duplicate')
        self.assertEqual([option['id'] for option in result['ambiguous_matches']], [self.customer.pk])
        WorkshopCustomer.objects.filter(pk=self.second_customer.pk).update(phone=self.customer.phone)
        result = self.run_tool('update_customer', {'customer_id': self.second_customer.pk, 'changes': {'notes': 'Separate record.'}})
        self.assertTrue(self.approve(result)['success'])

    def test_anon_customer_staff_and_inactive_owners_cannot_execute(self):
        technician = User.objects.create_user(username='tool-tech', role=User.Role.TECHNICIAN, is_staff=True, is_superuser=True)
        preview = self.run_tool('create_customer', self.new_customer)
        User.objects.filter(pk=self.owner.pk).update(is_active=False)
        for actor in (AnonymousUser(), self.account, technician, self.owner, self.other_owner.pk, User(pk=self.other_owner.pk)):
            with self.subTest(actor=actor):
                self.assertEqual(execute_tool(actor, 'search_customers', {'query': 'Nadia'})['code'], 'forbidden')
                self.assertEqual(self.approve(preview, user=actor)['code'], 'forbidden')
        self.assertIsNone(ToolConfirmation.objects.get().consumed_at)
        self.assertEqual(self.workshop.customers.count(), 2)

    def test_unconfigured_owner_cannot_access_records(self):
        owner = User.objects.create_user(username='tool-no-workshop', role=User.Role.WORKSHOP_ADMIN)
        result = execute_tool(owner, 'count_customers', {})
        self.assertEqual(result['code'], 'workshop_not_configured')
        self.assertEqual(result['data'], {})

    def test_confirmation_rolls_back_customer_write_if_consumption_fails(self):
        preview = self.run_tool('create_customer', self.new_customer)
        with (patch.object(ToolConfirmation, 'save', side_effect=IntegrityError('Isolated database failure')),
              self.assertLogs('assistant.tools', level='WARNING')):
            result = self.approve(preview)
        self.assertEqual(result['code'], 'database_error')
        self.assertFalse(result['success'])
        self.assertEqual(self.workshop.customers.count(), 2)
        self.assertIsNone(ToolConfirmation.objects.get().consumed_at)
        self.assertTrue(self.approve(preview)['success'])

    def test_confirmation_never_reports_success_inside_an_uncommitted_outer_transaction(self):
        preview = self.run_tool('create_customer', self.new_customer)
        with transaction.atomic():
            result = self.approve(preview)
            self.assertEqual(result['code'], 'transaction_required')
            self.assertEqual(self.workshop.customers.count(), 2)
        self.assertTrue(self.approve(preview)['success'])
