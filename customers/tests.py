from django.test import TestCase

# Create your tests here.
from datetime import timedelta
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.test import Client, TestCase
from django.urls import resolve, reverse

from workshops.models import Workshop

from .forms import WorkshopCustomerForm
from .models import WorkshopCustomer
from .views import CustomerCreateView, CustomerDetailView, CustomerListView, CustomerUpdateView


User = get_user_model()


class CustomerModelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username='customer-model-owner', role=User.Role.WORKSHOP_ADMIN)
        cls.other_owner = User.objects.create_user(username='other-customer-model-owner', role=User.Role.WORKSHOP_ADMIN)
        cls.workshop = Workshop.objects.create(name='Model workshop', owner=cls.owner)
        cls.other_workshop = Workshop.objects.create(name='Other model workshop', owner=cls.other_owner)

    def create_customer(self, **overrides):
        customer = WorkshopCustomer(**{
            'workshop': self.workshop, 'full_name': 'Maya Rahman', 'phone': '+880 1712-345678', **overrides,
        })
        customer.full_clean()
        customer.save()
        return customer

    def test_customer_defaults_and_workshop_relationship(self):
        user_count = User.objects.count()
        customer = self.create_customer()
        customer.refresh_from_db()

        self.assertEqual(list(self.workshop.customers.all()), [customer])
        self.assertIsNone(customer.account_id)
        for field in ('email', 'address', 'city', 'preferred_contact_method', 'notes'):
            self.assertEqual(getattr(customer, field), '')
        self.assertIsNotNone(customer.created_at)
        self.assertIsNotNone(customer.updated_at)
        self.assertEqual(User.objects.count(), user_count)
        self.assertEqual(str(customer), customer.full_name)

    def test_duplicate_names_and_phones_are_allowed_without_merging(self):
        first = self.create_customer()
        second = self.create_customer()
        third = self.create_customer(workshop=self.other_workshop)

        self.assertEqual(len({first.pk, second.pk, third.pk}), 3)
        self.assertEqual(self.workshop.customers.count(), 2)
        self.assertEqual(self.other_workshop.customers.count(), 1)

    def test_basic_field_validation_rejects_invalid_values(self):
        for field, value in (
            ('full_name', ''), ('full_name', '   '), ('full_name', 'x' * 256),
            ('phone', ''), ('phone', 'letters-only'), ('phone', '123'),
            ('phone', '1' * 16), ('email', 'invalid-email'), ('city', 'x' * 101),
            ('preferred_contact_method', 'unsupported'),
        ):
            with self.subTest(field=field, value=value):
                customer = WorkshopCustomer(**{
                    'workshop': self.workshop, 'full_name': 'Valid Name', 'phone': '01712345678', field: value,
                })
                with self.assertRaises(ValidationError) as error:
                    customer.full_clean()
                self.assertIn(field, error.exception.message_dict)

    def test_common_local_and_international_phone_formats_are_accepted(self):
        for phone in ('01712345678', '+880 1712-345678', '(212) 555-1234', '555.1234'):
            with self.subTest(phone=phone):
                self.create_customer(phone=phone)

    def test_email_contact_preference_requires_an_email_address(self):
        with self.assertRaises(ValidationError) as error:
            self.create_customer(preferred_contact_method=WorkshopCustomer.ContactMethod.EMAIL)

        self.assertIn('email', error.exception.message_dict)
        customer = self.create_customer(preferred_contact_method='email', email='maya@example.com')
        self.assertEqual(customer.get_preferred_contact_method_display(), 'Email')

    def test_workshop_is_required_and_unknown_workshops_are_rejected(self):
        for workshop_id in (None, self.other_workshop.pk + 1000):
            with self.subTest(workshop_id=workshop_id):
                customer = WorkshopCustomer(full_name='No workshop', phone='01712345678', workshop_id=workshop_id)
                with self.assertRaises(ValidationError) as error:
                    customer.full_clean()
                self.assertIn('workshop', error.exception.message_dict)

    def test_database_requires_workshop_and_nonempty_contact_fields(self):
        for overrides in ({'workshop': None}, {'full_name': ''}, {'phone': ''}):
            with self.subTest(overrides=overrides):
                # Use a savepoint so expected database failures do not break the test transaction.
                with self.assertRaises(IntegrityError), transaction.atomic():
                    WorkshopCustomer.objects.create(**{
                        'workshop': self.workshop, 'full_name': 'Valid Name', 'phone': '01712345678', **overrides,
                    })

    def test_workshop_deletion_is_protected(self):
        customer = self.create_customer()

        with self.assertRaises(ProtectedError):
            self.workshop.delete()

        self.assertTrue(WorkshopCustomer.objects.filter(pk=customer.pk).exists())
        self.assertTrue(Workshop.objects.filter(pk=self.workshop.pk).exists())

    def test_account_link_validates_customer_role(self):
        with self.assertRaises(ValidationError) as error:
            self.create_customer(account=self.owner)

        self.assertIn('account', error.exception.message_dict)

    def test_direct_customer_account_link_rejects_non_customer_roles(self):
        with self.assertRaises(ValidationError):
            WorkshopCustomer.objects.create(workshop=self.workshop, full_name='Direct write', phone='01712345678', account=self.owner)
        customer = self.create_customer()
        customer.account = self.owner
        with self.assertRaises(ValidationError):
            customer.save(update_fields={'account'})
        customer.refresh_from_db()
        self.assertIsNone(customer.account_id)

    def test_linked_customer_account_cannot_change_to_a_different_role(self):
        account = User.objects.create_user(username='linked-customer-role')
        self.create_customer(account=account)
        account.role = User.Role.TECHNICIAN
        with self.assertRaises(ValidationError) as error:
            account.save(update_fields={'role'})
        self.assertIn('role', error.exception.message_dict)
        account.refresh_from_db()
        self.assertEqual(account.role, User.Role.CUSTOMER)

    def test_deleting_a_linked_login_preserves_customer_records(self):
        account = User.objects.create_user(username='linked-customer-account')
        customer = self.create_customer(account=account)

        account.delete()

        customer.refresh_from_db()
        self.assertIsNone(customer.account_id)
        self.assertEqual(customer.full_name, 'Maya Rahman')
        self.assertEqual(customer.workshop, self.workshop)

    def test_notes_and_timestamps_persist(self):
        customer = self.create_customer(notes='Initial workshop note.')
        original_created_at = customer.created_at
        later = customer.updated_at + timedelta(seconds=1)
        with patch('django.utils.timezone.now', return_value=later):
            customer.notes = 'Updated note.\nKeep this second line.'
            customer.save()
        customer.refresh_from_db()

        self.assertEqual(customer.notes, 'Updated note.\nKeep this second line.')
        self.assertEqual(customer.created_at, original_created_at)
        self.assertEqual(customer.updated_at, later)

    def test_default_ordering_is_by_name_then_primary_key(self):
        last = self.create_customer(full_name='Zulu Customer')
        first = self.create_customer(full_name='Alpha Customer')
        second = self.create_customer(full_name='Alpha Customer')

        self.assertEqual(list(WorkshopCustomer.objects.all()), [first, second, last])


class CustomerPageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username='customer-page-owner', role=User.Role.WORKSHOP_ADMIN)
        cls.other_owner = User.objects.create_user(username='other-customer-page-owner', role=User.Role.WORKSHOP_ADMIN)
        cls.unconfigured = User.objects.create_user(username='unconfigured-customer-admin', role=User.Role.WORKSHOP_ADMIN)
        cls.workshop = Workshop.objects.create(name='Workshop A', owner=cls.owner)
        cls.other_workshop = Workshop.objects.create(name='Workshop B', owner=cls.other_owner)
        cls.customer = WorkshopCustomer.objects.create(
            workshop=cls.workshop, full_name='Maya Rahman', phone='+880 1712-345678',
            email='maya@example.com', address='12 Main Road\nGround floor', city='Dhaka',
            preferred_contact_method='whatsapp', notes='Customer prefers afternoon visits.\nCall before repairs.',
        )
        cls.second_customer = WorkshopCustomer.objects.create(
            workshop=cls.workshop, full_name='Nadia Karim', phone='01812345678',
        )
        cls.foreign_customer = WorkshopCustomer.objects.create(
            workshop=cls.other_workshop, full_name='Other Private Customer', phone='01998765432',
            email='private@example.com', notes='Private notes from another workshop.',
        )
        cls.roles = {
            role: User.objects.create_user(username=f'customer-page-{role}', role=role)
            for role in (*[role for role in User.Role if role != User.Role.WORKSHOP_ADMIN], 'unknown')
        }

    def setUp(self):
        # Exercise actual CSRF middleware for every customer write request.
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(self.owner)
        self.list_url = reverse('customers:list')
        self.add_url = reverse('customers:add')
        self.detail_url = reverse('customers:detail', args=[self.customer.pk])
        self.edit_url = reverse('customers:edit', args=[self.customer.pk])
        self.data = {
            'full_name': 'New Walk-in Customer', 'phone': '+880 1612-345678',
            'email': 'walkin@example.com', 'address': '25 New Road', 'city': 'Dhaka',
            'preferred_contact_method': 'phone', 'notes': 'Inspect the vehicle before calling.\nAfternoon contact preferred.',
        }

    def snapshot(self):
        return list(WorkshopCustomer.objects.order_by('pk').values())

    def csrf_token(self):
        return self.client.cookies[settings.CSRF_COOKIE_NAME].value

    def post_customer(self, url=None, **overrides):
        self.client.get(reverse('accounts:login'))
        return self.client.post(url or self.add_url, {
            **self.data, 'csrfmiddlewaretoken': self.csrf_token(), **overrides,
        })

    def test_routes_resolve_to_customer_views(self):
        for url, expected, view in (
            (self.list_url, '/customers/', CustomerListView),
            (self.add_url, '/customers/add/', CustomerCreateView),
            (self.detail_url, f'/customers/{self.customer.pk}/', CustomerDetailView),
            (self.edit_url, f'/customers/{self.customer.pk}/edit/', CustomerUpdateView),
        ):
            with self.subTest(url=url):
                self.assertEqual(url, expected)
                self.assertIs(resolve(url).func.view_class, view)

    def test_list_renders_only_customers_from_the_owned_workshop(self):
        response = self.client.get(self.list_url)

        self.assertEqual(list(response.context['customers']), [self.customer, self.second_customer])
        for value in (self.customer.full_name, self.customer.phone, self.customer.email, 'Customer since', 'View Profile', 'Add Customer'):
            self.assertContains(response, value)
        self.assertNotContains(response, self.foreign_customer.full_name)
        self.assertNotContains(response, self.foreign_customer.email)
        self.assertTemplateUsed(response, 'customers/customer_list.html')

    def test_empty_workshop_has_a_clear_customer_empty_state(self):
        WorkshopCustomer.objects.filter(workshop=self.workshop).delete()

        response = self.client.get(self.list_url)

        self.assertContains(response, 'No customers yet')
        self.assertContains(response, f'href="{self.add_url}"')
        self.assertNotContains(response, self.foreign_customer.full_name)

    def test_form_exposes_only_customer_details_and_has_csrf(self):
        self.assertEqual(tuple(WorkshopCustomerForm().fields), tuple(self.data))
        for url in (self.add_url, self.edit_url):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertContains(response, 'name="csrfmiddlewaretoken"')
                for field in self.data:
                    self.assertContains(response, f'name="{field}"')
                for field in ('workshop', 'workshop_id', 'account', 'account_id', 'created_at', 'updated_at'):
                    self.assertNotContains(response, f'name="{field}"')

    def test_walk_in_registration_persists_details_without_creating_or_linking_a_login(self):
        User.objects.create_user(username='existing-matching-email', email=self.data['email'])
        user_count = User.objects.count()
        workshop_count = Workshop.objects.count()

        response = self.post_customer()

        customer = WorkshopCustomer.objects.get(full_name=self.data['full_name'])
        self.assertRedirects(response, reverse('customers:detail', args=[customer.pk]), fetch_redirect_response=False)
        for field, value in self.data.items():
            self.assertEqual(getattr(customer, field), value)
        self.assertEqual(customer.workshop, self.workshop)
        self.assertIsNone(customer.account_id)
        self.assertEqual(User.objects.count(), user_count)
        self.assertEqual(Workshop.objects.count(), workshop_count)
        detail = self.client.get(response.url)
        self.assertContains(detail, CustomerCreateView.success_message)
        self.assertNotContains(self.client.get(response.url), CustomerCreateView.success_message)

    def test_registration_ignores_forged_relationship_and_authentication_fields(self):
        account = self.roles[User.Role.CUSTOMER]
        user_count = User.objects.count()

        response = self.post_customer(
            workshop=self.other_workshop.pk, workshop_id=self.other_workshop.pk,
            account=account.pk, account_id=account.pk, owner=self.other_owner.pk,
            username='forged-new-account', password='forged-password', role='workshop_admin',
            is_staff='True', is_superuser='1', next='https://attacker.example/',
        )

        customer = WorkshopCustomer.objects.get(full_name=self.data['full_name'])
        self.assertRedirects(response, reverse('customers:detail', args=[customer.pk]))
        self.assertEqual(customer.workshop, self.workshop)
        self.assertIsNone(customer.account_id)
        self.assertEqual(User.objects.count(), user_count)
        self.owner.refresh_from_db()
        self.assertFalse(self.owner.is_staff)
        self.assertFalse(self.owner.is_superuser)
        self.assertEqual(self.owner.role, User.Role.WORKSHOP_ADMIN)

    def test_registering_duplicate_details_creates_separate_records(self):
        first = self.post_customer(full_name=self.customer.full_name, phone=self.customer.phone)
        second = self.post_customer(full_name=self.customer.full_name, phone=self.customer.phone)

        self.assertNotEqual(first.url, second.url)
        self.assertEqual(self.workshop.customers.filter(full_name=self.customer.full_name).count(), 3)

    def test_edit_persists_notes_and_preserves_workshop_and_account_link(self):
        account = self.roles[User.Role.CUSTOMER]
        WorkshopCustomer.objects.filter(pk=self.customer.pk).update(account=account)
        created_at = self.customer.created_at
        old_updated_at = self.customer.updated_at
        user_count = User.objects.count()

        response = self.post_customer(
            self.edit_url, workshop=self.other_workshop.pk, workshop_id=self.other_workshop.pk,
            account=self.other_owner.pk, account_id=self.other_owner.pk,
            created_at='2000-01-01T00:00:00Z', updated_at='2000-01-01T00:00:00Z',
        )

        self.assertRedirects(response, self.detail_url, fetch_redirect_response=False)
        self.customer.refresh_from_db()
        for field, value in self.data.items():
            self.assertEqual(getattr(self.customer, field), value)
        self.assertEqual(self.customer.workshop, self.workshop)
        self.assertEqual(self.customer.account, account)
        self.assertEqual(self.customer.created_at, created_at)
        self.assertGreater(self.customer.updated_at, old_updated_at)
        self.assertEqual(User.objects.count(), user_count)
        self.assertContains(self.client.get(self.detail_url), CustomerUpdateView.success_message)

    def test_invalid_add_and_edit_submissions_show_errors_without_saving(self):
        before = self.snapshot()
        for url in (self.add_url, self.edit_url):
            for field, value in (
                ('full_name', ''), ('full_name', '   '), ('phone', ''), ('phone', 'not-a-phone'),
                ('email', 'invalid-email'), ('city', 'x' * 101), ('full_name', 'x' * 256),
                ('preferred_contact_method', 'unsupported'),
            ):
                with self.subTest(url=url, field=field):
                    response = self.post_customer(url, **{field: value})

                    self.assertEqual(response.status_code, 200)
                    self.assertIn(field, response.context['form'].errors)
                    self.assertContains(response, 'Please correct the errors below.')
                    self.assertEqual(self.snapshot(), before)

    def test_email_preference_cross_field_validation_is_shown_in_the_form(self):
        before = self.snapshot()

        response = self.post_customer(email='', preferred_contact_method='email')

        self.assertIn('email', response.context['form'].errors)
        self.assertContains(response, 'Add an email address')
        self.assertEqual(self.snapshot(), before)

    def test_invalid_form_preserves_entered_notes_and_contact_details(self):
        response = self.post_customer(phone='invalid-phone')

        self.assertContains(response, self.data['full_name'])
        self.assertContains(response, 'Inspect the vehicle before calling.')
        self.assertContains(response, 'aria-invalid="true"')

    def test_optional_details_can_be_cleared(self):
        response = self.post_customer(self.edit_url, **dict.fromkeys(
            ('email', 'address', 'city', 'preferred_contact_method', 'notes'), '',
        ))

        self.assertRedirects(response, self.detail_url)
        self.customer.refresh_from_db()
        for field in ('email', 'address', 'city', 'preferred_contact_method', 'notes'):
            self.assertEqual(getattr(self.customer, field), '')

    def test_profile_uses_real_details_notes_and_empty_related_sections(self):
        response = self.client.get(self.detail_url)

        for field in ('full_name', 'phone', 'email', 'city'):
            self.assertContains(response, getattr(self.customer, field))
        self.assertContains(response, 'Customer prefers afternoon visits.<br>Call before repairs.')
        self.assertContains(response, '12 Main Road<br>Ground floor')
        self.assertContains(response, 'WhatsApp')
        for heading in ('Overview', 'Vehicles', 'Recent Service Activity', 'Open Jobs', 'Customer Notes', 'Billing Snapshot'):
            self.assertContains(response, heading)
        self.assertContains(response, 'No records available', count=1)
        for message in ('No vehicles registered', 'No completed service', 'No open jobs'):
            self.assertContains(response, message)
        self.assertNotContains(response, self.foreign_customer.full_name)
        self.assertNotContains(response, self.foreign_customer.notes)
        self.assertContains(response, 'href="#customer-vehicles"')
        self.assertContains(response, 'href="#customer-service-history"')
        self.assertContains(response, 'href="#customer-open-jobs"')
        self.assertNotContains(response, 'type="button" disabled>Billing')
        self.assertContains(response, f'href="{reverse("vehicles:add")}?source=customer&amp;customer={self.customer.pk}"')
        self.assertNotContains(response, 'Create invoice')

    def test_profile_optional_details_have_readable_placeholders(self):
        response = self.client.get(reverse('customers:detail', args=[self.second_customer.pk]))

        self.assertContains(response, 'Not added')
        self.assertContains(response, 'Not specified')
        self.assertContains(response, 'No notes added yet.')

    def test_cross_workshop_get_and_head_return_404(self):
        for route in ('detail', 'edit'):
            url = reverse(f'customers:{route}', args=[self.foreign_customer.pk])
            for method in ('get', 'head'):
                with self.subTest(route=route, method=method):
                    response = getattr(self.client, method)(url)
                    self.assertEqual(response.status_code, 404)
                    if method == 'get':
                        self.assertNotContains(response, self.foreign_customer.full_name, status_code=404)

    def test_cross_workshop_post_returns_404_and_preserves_records(self):
        before = self.snapshot()

        response = self.post_customer(
            reverse('customers:edit', args=[self.foreign_customer.pk]), workshop=self.workshop.pk,
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.snapshot(), before)

    def test_missing_customer_returns_404(self):
        for route in ('detail', 'edit'):
            self.assertEqual(self.client.get(reverse(f'customers:{route}', args=[999999])).status_code, 404)

    def test_search_by_name_phone_and_email_is_case_insensitive_and_scoped(self):
        for query, expected in (
            ('maYA', [self.customer]), ('1712', [self.customer]), ('MAYA@EXAMPLE', [self.customer]),
            ('nadia', [self.second_customer]), ('private@example.com', []), ('Other Private', []),
        ):
            with self.subTest(query=query):
                response = self.client.get(self.list_url, {'q': query, 'workshop': self.other_workshop.pk})

                self.assertEqual(list(response.context['customers']), expected)
                self.assertNotContains(response, self.foreign_customer.full_name)

    def test_search_trims_whitespace_and_has_a_no_matches_state(self):
        response = self.client.get(self.list_url, {'q': '  Maya  '})
        self.assertEqual(list(response.context['customers']), [self.customer])
        response = self.client.get(self.list_url, {'q': 'No matching name'})
        self.assertContains(response, 'No matching customers')
        self.assertContains(response, 'Clear search')

    def test_search_validates_length_and_escapes_submitted_text(self):
        response = self.client.get(self.list_url, {'q': 'x' * 256})
        self.assertEqual(list(response.context['customers']), [])
        self.assertIn('q', response.context['search_form'].errors)
        response = self.client.get(self.list_url, {'q': '<script>alert(1)</script>'})
        self.assertNotContains(response, '<script>alert(1)</script>')
        self.assertContains(response, '&lt;script&gt;')

    def test_pagination_preserves_search_and_workshop_scope(self):
        WorkshopCustomer.objects.bulk_create([
            WorkshopCustomer(workshop=self.workshop, full_name=f'Paged Customer {index:02d}', phone='01712345678')
            for index in range(21)
        ])
        WorkshopCustomer.objects.create(workshop=self.other_workshop, full_name='Paged Private', phone='01712345678')

        first = self.client.get(self.list_url, {'q': 'Paged'})
        second = self.client.get(self.list_url, {'q': 'Paged', 'page': 2})

        self.assertEqual(first.context['paginator'].count, 21)
        self.assertEqual(len(first.context['customers']), 20)
        self.assertEqual(len(second.context['customers']), 1)
        self.assertContains(first, 'q=Paged&amp;page=2')
        self.assertNotContains(first, 'Paged Private')
        self.assertNotContains(second, 'Paged Private')

    def test_workshop_and_account_query_parameters_do_not_select_records(self):
        for url in (self.list_url, self.detail_url, self.edit_url):
            response = self.client.get(url, {'workshop': self.other_workshop.pk, 'account': self.other_owner.pk, 'pk': self.foreign_customer.pk})
            self.assertEqual(response.status_code, 200)
            self.assertNotContains(response, self.foreign_customer.full_name)
            if url != self.list_url:
                self.assertEqual(response.context['customer'], self.customer)

    def test_other_admin_sees_only_their_workshop_customers(self):
        self.client.force_login(self.other_owner)
        response = self.client.get(self.list_url)

        self.assertEqual(list(response.context['customers']), [self.foreign_customer])
        self.assertEqual(self.client.get(self.detail_url).status_code, 404)

    def test_anonymous_safe_requests_redirect_to_login(self):
        self.client.logout()
        for url in (self.list_url, self.add_url, self.detail_url, self.edit_url):
            for method in ('get', 'head', 'options'):
                with self.subTest(url=url, method=method):
                    self.assertRedirects(
                        getattr(self.client, method)(url), f'{reverse("accounts:login")}?next={url}',
                        fetch_redirect_response=False,
                    )

    def test_anonymous_posts_with_valid_csrf_redirect_without_creating_records(self):
        self.client.logout()
        before = self.snapshot()
        for url in (self.add_url, self.edit_url):
            response = self.post_customer(url)
            self.assertRedirects(response, f'{reverse("accounts:login")}?next={url}', fetch_redirect_response=False)
        self.assertEqual(self.snapshot(), before)

    def test_customer_reserved_and_unknown_roles_receive_403(self):
        before = self.snapshot()
        for role, user in self.roles.items():
            self.client.force_login(user)
            self.client.get(reverse('accounts:login'))
            for url in (self.list_url, self.add_url, self.detail_url, self.edit_url):
                for method in ('get', 'head', 'options', 'post'):
                    with self.subTest(role=role, url=url, method=method):
                        response = getattr(self.client, method)(url, HTTP_X_CSRFTOKEN=self.csrf_token())
                        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.snapshot(), before)

    def test_linked_customer_login_has_no_workshop_side_access(self):
        account = self.roles[User.Role.CUSTOMER]
        WorkshopCustomer.objects.filter(pk=self.customer.pk).update(account=account)
        self.client.force_login(account)

        self.assertEqual(self.client.get(self.detail_url).status_code, 403)
        self.assertEqual(self.client.get(self.edit_url).status_code, 403)

    def test_django_admin_flags_do_not_override_business_permissions(self):
        account = self.roles[User.Role.CUSTOMER]
        User.objects.filter(pk=account.pk).update(is_staff=True, is_superuser=True)
        self.client.force_login(account)

        for url in (self.list_url, self.add_url, self.detail_url, self.edit_url):
            self.assertEqual(self.client.get(url).status_code, 403)

    def test_role_change_revokes_access_on_the_next_request(self):
        self.assertEqual(self.client.get(self.list_url).status_code, 200)
        User.objects.filter(pk=self.owner.pk).update(role=User.Role.TECHNICIAN)

        self.assertEqual(self.client.get(self.list_url).status_code, 403)
        self.assertEqual(self.post_customer().status_code, 403)

    def test_unconfigured_admin_gets_safe_messages_without_foreign_customer_data(self):
        self.client.force_login(self.unconfigured)
        before = self.snapshot()
        for url, status in ((self.list_url, 200), (self.add_url, 200), (self.detail_url, 404), (self.edit_url, 404)):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertContains(response, 'Workshop not configured', status_code=status)
                self.assertNotContains(response, self.customer.full_name, status_code=status)
                self.assertNotContains(response, 'name="full_name"', status_code=status)
        self.assertEqual(self.snapshot(), before)

    def test_unconfigured_admin_posts_cannot_create_customers_workshops_or_logins(self):
        self.client.force_login(self.unconfigured)
        before = self.snapshot()
        counts = (Workshop.objects.count(), User.objects.count())

        for url, status in ((self.add_url, 200), (self.edit_url, 404)):
            response = self.post_customer(url, workshop=self.workshop.pk)
            self.assertContains(response, 'Workshop not configured', status_code=status)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual((Workshop.objects.count(), User.objects.count()), counts)

    def test_get_head_and_options_never_modify_customer_records(self):
        before = self.snapshot()
        for url in (self.list_url, self.add_url, self.detail_url, self.edit_url):
            for method in ('get', 'head', 'options'):
                response = getattr(self.client, method)(url, {'full_name': 'Unexpected update'})
                self.assertEqual(response.status_code, 200)
        self.assertEqual(self.snapshot(), before)

    def test_read_only_pages_and_unsupported_write_methods_cannot_save(self):
        self.client.get(self.add_url)
        before = self.snapshot()
        for url, methods in (
            (self.list_url, ('post', 'put', 'patch', 'delete')),
            (self.detail_url, ('post', 'put', 'patch', 'delete')),
            (self.add_url, ('put', 'patch', 'delete')),
            (self.edit_url, ('put', 'patch', 'delete')),
        ):
            for method in methods:
                with self.subTest(url=url, method=method):
                    response = getattr(self.client, method)(url, HTTP_X_CSRFTOKEN=self.csrf_token())
                    self.assertEqual(response.status_code, 405)
        self.assertEqual(self.snapshot(), before)

    def test_add_and_edit_require_csrf_cookie_and_token(self):
        before = self.snapshot()
        for url in (self.add_url, self.edit_url):
            response = self.client.post(url, self.data)
            self.assertEqual(response.status_code, 403)
        self.assertEqual(self.snapshot(), before)

    def test_add_and_edit_reject_invalid_csrf_and_cross_origin_posts(self):
        self.client.get(self.add_url)
        before = self.snapshot()
        for url in (self.add_url, self.edit_url):
            for token in (None, 'invalid-token'):
                data = self.data.copy()
                if token is not None:
                    data['csrfmiddlewaretoken'] = token
                self.assertEqual(self.client.post(url, data).status_code, 403)
            response = self.client.post(url, {
                **self.data, 'csrfmiddlewaretoken': self.csrf_token(),
            }, HTTP_ORIGIN='https://attacker.example')
            self.assertEqual(response.status_code, 403)
        self.assertEqual(self.snapshot(), before)

    def test_customer_text_is_escaped_on_list_profile_and_edit_pages(self):
        WorkshopCustomer.objects.filter(pk=self.customer.pk).update(
            full_name='<script>alert("name")</script>', notes='<script>alert("notes")</script>',
        )
        for url in (self.list_url, self.detail_url, self.edit_url):
            response = self.client.get(url)
            self.assertContains(response, '&lt;script&gt;')
            self.assertNotContains(response, '<script>alert(')

    def test_pages_reuse_workshop_shell_and_private_cache_headers(self):
        for url in (self.list_url, self.add_url, self.detail_url, self.edit_url):
            response = self.client.get(url)
            self.assertTemplateUsed(response, 'base.html')
            self.assertTemplateUsed(response, 'components/sidebar.html')
            self.assertTemplateUsed(response, 'components/navbar.html')
            self.assertContains(response, 'css/workshopos.css')
            self.assertContains(response, 'css/customers.css')
            self.assertContains(response, f'href="{self.list_url}" aria-current="page"')
            self.assertIn('no-store', response.headers['Cache-Control'])

    def test_sidebar_link_is_available_to_admins_but_not_customer_logins(self):
        self.assertContains(self.client.get(reverse('workshops:dashboard')), f'href="{self.list_url}"')
        self.client.force_login(self.roles[User.Role.CUSTOMER])
        self.assertNotContains(self.client.get(reverse('accounts:customer_welcome')), f'href="{self.list_url}"')
