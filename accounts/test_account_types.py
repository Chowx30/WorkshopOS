from unittest.mock import patch
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth import SESSION_KEY
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import Client, TestCase
from django.urls import resolve, reverse

from customers.models import WorkshopCustomer
from inventory.models import InventoryItem
from job_cards.models import JobCard
from vehicles.models import Vehicle
from workshops.forms import WorkshopForm
from workshops.models import Workshop

from .forms import CustomerRegistrationForm, WorkshopOwnerRegistrationForm, WorkshopRegistrationForm
from .models import User
from .views import WorkshopOwnerRegistrationView


class AccountTypeLoginTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.password = 'Account-type!Login-Test-7264'
        cls.customer = User.objects.create_user(username='type-car-owner', password=cls.password)
        cls.owner = User.objects.create_user(username='type-workshop-owner', password=cls.password, role='workshop_admin')
        cls.deferred = [User.objects.create_user(username=f'type-{role}', password=cls.password, role=role) for role in ('technician', 'service_advisor', 'inventory_billing')]

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.url = reverse('accounts:login')

    def login(self, user, selection, **overrides):
        self.client.get(self.url)
        return self.client.post(self.url, {
            'username': user.username, 'password': self.password, 'account_type': selection,
            'csrfmiddlewaretoken': self.client.cookies[settings.CSRF_COOKIE_NAME].value, **overrides,
        })

    def test_login_has_account_choices_and_both_registration_links(self):
        response = self.client.get(self.url)
        for text in ('Car Owner', 'Workshop Owner', 'Sign in as', 'Sign up', reverse('accounts:register'), reverse('accounts:workshop_register')):
            self.assertContains(response, text)
        self.assertEqual(response.context['form']['account_type'].value(), 'customer')

    def test_query_string_preselects_only_supported_types(self):
        response = self.client.get(self.url, {'account_type': 'workshop_admin'})
        self.assertEqual(response.context['form']['account_type'].value(), 'workshop_admin')
        for selection in ('technician', 'superuser', '<script>'):
            response = self.client.get(self.url, {'account_type': selection})
            self.assertEqual(response.context['form']['account_type'].value(), 'customer')
            self.assertNotContains(response, '<script>')
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_matching_types_keep_the_existing_role_destinations(self):
        for user, selection, destination in ((self.customer, 'customer', 'customer_portal:dashboard'), (self.owner, 'workshop_admin', 'workshops:dashboard')):
            self.client.logout()
            response = self.login(user, selection)
            self.assertRedirects(response, reverse(destination))
            self.assertEqual(self.client.session[SESSION_KEY], str(user.pk))

    def test_mismatch_and_invalid_credentials_have_the_same_error_and_no_session(self):
        errors = []
        for user, selection, overrides in (
            (self.customer, 'workshop_admin', {}), (self.owner, 'customer', {}),
            (self.customer, 'customer', {'password': 'Wrong password'}),
            (self.customer, 'customer', {'username': 'unknown-account'}),
        ):
            response = self.login(user, selection, **overrides)
            self.assertEqual(response.status_code, 200)
            errors.append(list(response.context['form'].non_field_errors()))
            self.assertIsNone(response.context['form'].get_user())
            self.assertNotIn(SESSION_KEY, self.client.session)
        self.assertTrue(all(error == errors[0] for error in errors))
        for user in (self.customer, self.owner):
            user.refresh_from_db()
            self.assertIsNone(user.last_login)

    def test_selection_and_forged_flags_never_modify_the_stored_role(self):
        self.assertEqual(self.login(self.customer, 'workshop_admin', role='workshop_admin', is_staff='1', is_superuser='1').status_code, 200)
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.role, 'customer')
        self.assertFalse(self.customer.is_staff)
        self.assertFalse(self.customer.is_superuser)
        self.assertNotIn(SESSION_KEY, self.client.session)
        self.assertEqual(Workshop.objects.count(), 0)

    def test_unknown_account_type_cannot_authenticate_even_with_correct_credentials(self):
        for selection in ('technician', 'admin', 'superuser', '<script>alert(1)</script>'):
            response = self.login(self.owner, selection)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context['form'].errors)
            self.assertNotIn(SESSION_KEY, self.client.session)
            self.assertNotContains(response, '<script>alert(1)</script>')

    def test_deferred_roles_cannot_use_either_public_account_type(self):
        for user in self.deferred:
            for selection in ('customer', 'workshop_admin'):
                response = self.login(user, selection)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, 'Please enter a correct username and password.')
                self.assertNotIn(SESSION_KEY, self.client.session)

    def test_inactive_user_cannot_log_in_through_a_matching_type(self):
        self.owner.is_active = False
        self.owner.save(update_fields=['is_active'])
        self.assertEqual(self.login(self.owner, 'workshop_admin').status_code, 200)
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_type_selection_preserves_safe_and_cross_role_redirect_validation(self):
        car_url, owner_url = reverse('customer_portal:dashboard'), reverse('workshops:dashboard')
        for user, selection, permitted, forbidden in ((self.customer, 'customer', car_url, owner_url), (self.owner, 'workshop_admin', owner_url, car_url)):
            for target, expected in ((f'{permitted}?from=login', f'{permitted}?from=login'), (forbidden, permitted), (f'https://attacker.example{permitted}', permitted)):
                self.client.logout()
                self.assertRedirects(self.login(user, selection, next=target), expected, fetch_redirect_response=False)

    def test_selected_login_still_requires_csrf_and_masks_passwords(self):
        self.assertEqual(self.client.post(self.url, {'username': self.owner.username, 'password': self.password, 'account_type': 'workshop_admin'}).status_code, 403)
        self.assertNotContains(self.login(self.owner, 'customer'), self.password)
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_selected_car_owner_still_cannot_access_workshop_modules(self):
        self.login(self.customer, 'customer')
        for name in ('workshops:dashboard', 'workshops:profile', 'customers:list', 'inventory:list', 'vehicles:add', 'job_cards:list'):
            self.assertEqual(self.client.get(reverse(name)).status_code, 403)


class WorkshopOwnerRegistrationTests(TestCase):
    password = 'Violet!Workshop-Owner-Clockwork-7264'

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.url = reverse('accounts:workshop_register')
        self.owner_data = {'username': 'new-workshop-owner', 'first_name': 'Nadia', 'last_name': 'Rahman', 'email': 'owner@example.com', 'password1': self.password, 'password2': self.password}
        self.workshop_data = {'name': 'Registered Workshop', 'phone': '+880 1712-345678', 'email': 'service@example.com', 'address': '12 Main Road', 'area': 'Mirpur', 'city': 'Dhaka', 'description': 'Independent automotive workshop.'}
        self.data = {**{f'owner-{key}': value for key, value in self.owner_data.items()}, **{f'workshop-{key}': value for key, value in self.workshop_data.items()}}

    def post(self, **overrides):
        self.client.get(reverse('accounts:login'))
        return self.client.post(self.url, {**self.data, 'csrfmiddlewaretoken': self.client.cookies[settings.CSRF_COOKIE_NAME].value, **overrides})

    def assert_no_records(self):
        self.assertEqual(User.objects.count(), 0)
        self.assertEqual(Workshop.objects.count(), 0)

    def test_public_route_reuses_the_existing_authentication_layout(self):
        response = self.client.get(self.url)
        self.assertEqual(self.url, '/accounts/workshop/register/')
        self.assertIs(resolve(self.url).func.view_class, WorkshopOwnerRegistrationView)
        self.assertEqual(response.status_code, 200)
        for template in ('base_auth.html', 'accounts/login.html', 'accounts/workshop_register.html'):
            self.assertTemplateUsed(response, template)
        self.assertContains(response, 'images/login-workshop.png')
        self.assertContains(response, 'name="csrfmiddlewaretoken"')
        self.assertNotContains(response, 'workshopSidebar')
        self.assertIn('no-store', response['Cache-Control'])
        self.assert_no_records()

    def test_forms_expose_only_the_allowed_account_and_profile_fields(self):
        self.assertEqual(set(WorkshopOwnerRegistrationForm().fields), set(self.owner_data))
        self.assertEqual(set(WorkshopRegistrationForm().fields), set(self.workshop_data))
        response = self.client.get(self.url)
        for field in self.data:
            self.assertContains(response, f'name="{field}"')
        for field in ('owner-role', 'owner-is_staff', 'owner-is_superuser', 'workshop-owner', 'workshop-is_active', 'workshop-created_at'):
            self.assertNotContains(response, f'name="{field}"')

    def test_signup_and_profile_forms_accept_the_same_phone_formats(self):
        for phone, valid in (('+880 (1712) 345-678', True), ('017.1234.5678', True), ('123456', False), ('call me', False)):
            with self.subTest(phone=phone):
                data = {**self.workshop_data, 'phone': phone}
                self.assertEqual(WorkshopRegistrationForm(data).is_valid(), valid)
                self.assertEqual(WorkshopForm(data).is_valid(), valid)
        self.assertIn('phone', WorkshopRegistrationForm({**self.workshop_data, 'phone': ''}).errors)
        self.assertTrue(WorkshopForm({**self.workshop_data, 'phone': ''}).is_valid())

    def test_success_creates_one_hashed_owner_and_one_workshop_without_login(self):
        response = self.post()
        destination = reverse('accounts:login') + '?' + urlencode({'account_type': 'workshop_admin'})
        self.assertRedirects(response, destination, fetch_redirect_response=False)
        self.assertEqual(User.objects.count(), 1)
        self.assertEqual(Workshop.objects.count(), 1)
        owner = User.objects.get(username=self.owner_data['username'])
        workshop = Workshop.objects.get(owner=owner)
        self.assertEqual(owner.role, 'workshop_admin')
        self.assertFalse(owner.is_staff)
        self.assertFalse(owner.is_superuser)
        self.assertTrue(owner.check_password(self.password))
        self.assertNotEqual(owner.password, self.password)
        self.assertEqual(owner.workshop, workshop)
        for field in ('username', 'first_name', 'last_name', 'email'):
            self.assertEqual(getattr(owner, field), self.owner_data[field])
        for field, value in self.workshop_data.items():
            self.assertEqual(getattr(workshop, field), value)
        self.assertTrue(workshop.is_active)
        workshop.full_clean()
        for model in (WorkshopCustomer, InventoryItem, Vehicle, JobCard):
            self.assertEqual(model.objects.count(), 0)
        self.assertNotIn(SESSION_KEY, self.client.session)
        login = self.client.get(destination)
        self.assertContains(login, 'Your Workshop Owner account and workshop have been created.')
        self.assertEqual(login.context['form']['account_type'].value(), 'workshop_admin')
        self.assertNotContains(self.client.get(destination), 'Your Workshop Owner account and workshop have been created.')

    def test_description_is_optional_and_other_workshop_fields_are_required(self):
        form = WorkshopRegistrationForm()
        self.assertFalse(form.fields['description'].required)
        self.assertTrue(all(field.required for name, field in form.fields.items() if name != 'description'))
        self.assertEqual(self.post(**{'workshop-description': ''}).status_code, 302)
        self.assertEqual(Workshop.objects.get().description, '')

    def test_invalid_owner_or_workshop_data_never_saves_either_record(self):
        for field, value in (('owner-first_name', ''), ('owner-last_name', ''), ('owner-email', 'bad-email'), ('owner-username', ''), ('workshop-name', '   '), ('workshop-name', 'x' * 256), ('workshop-phone', '123'), ('workshop-phone', 'letters'), ('workshop-email', 'invalid'), ('workshop-address', '   '), ('workshop-area', ''), ('workshop-city', '')):
            with self.subTest(field=field):
                response = self.post(**{field: value})
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.context['owner_form'].errors or response.context['workshop_form'].errors)
                self.assert_no_records()

    def test_password_rules_and_confirmation_are_enforced(self):
        for overrides in ({'owner-password1': 'short', 'owner-password2': 'short'}, {'owner-password1': '123456789', 'owner-password2': '123456789'}, {'owner-password1': 'password123', 'owner-password2': 'password123'}, {'owner-password2': 'Different-password!7264'}, {'owner-password1': ''}):
            response = self.post(**overrides)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context['owner_form'].errors)
            self.assert_no_records()

    def test_both_forms_show_errors_and_keep_details_without_reflecting_passwords(self):
        response = self.post(**{'owner-email': 'bad-email', 'workshop-phone': 'bad-phone'})
        self.assertIn('email', response.context['owner_form'].errors)
        self.assertIn('phone', response.context['workshop_form'].errors)
        self.assertContains(response, 'Registered Workshop')
        self.assertContains(response, 'new-workshop-owner')
        self.assertNotContains(response, self.password)
        self.assertIn('owner-password1', response.wsgi_request.sensitive_post_parameters)
        self.assertIn('owner-password2', response.wsgi_request.sensitive_post_parameters)
        self.assert_no_records()

    def test_invalid_workshop_prevents_the_owner_save(self):
        with patch('accounts.views.WorkshopOwnerRegistrationForm.save') as save:
            self.post(**{'workshop-name': ''})
        save.assert_not_called()
        self.assert_no_records()

    def test_duplicate_username_cannot_promote_an_existing_customer(self):
        existing = User.objects.create_user(username='existing-owner')
        response = self.post(**{'owner-username': 'EXISTING-OWNER'})
        self.assertEqual(response.status_code, 200)
        self.assertIn('username', response.context['owner_form'].errors)
        self.assertEqual(User.objects.count(), 1)
        self.assertEqual(Workshop.objects.count(), 0)
        existing.refresh_from_db()
        self.assertEqual(existing.role, 'customer')

    def test_existing_owner_username_cannot_receive_another_workshop(self):
        owner = User.objects.create_user(username=self.owner_data['username'], role='workshop_admin')
        original = Workshop.objects.create(owner=owner, name='Original workshop')
        self.assertEqual(self.post().status_code, 200)
        self.assertEqual(User.objects.count(), 1)
        self.assertEqual(list(Workshop.objects.all()), [original])

    def test_workshop_database_failure_rolls_back_the_already_saved_owner(self):
        def fail_save(workshop, *args, **kwargs):
            self.assertTrue(User.objects.filter(username=self.owner_data['username']).exists())
            raise IntegrityError('Internal database detail must stay private')
        with patch('workshops.models.Workshop.save', autospec=True, side_effect=fail_save):
            response = self.post()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'We could not create your account. Please try again.')
        self.assertNotContains(response, 'Internal database detail')
        self.assert_no_records()

    def test_workshop_full_validation_failure_rolls_back_the_owner(self):
        original_clean = Workshop.full_clean
        def fail_owned_workshop(workshop, *args, **kwargs):
            if workshop.owner_id:
                self.assertTrue(User.objects.filter(pk=workshop.owner_id).exists())
                raise ValidationError('Please review the workshop information.')
            return original_clean(workshop, *args, **kwargs)
        with patch('workshops.models.Workshop.full_clean', autospec=True, side_effect=fail_owned_workshop):
            response = self.post()
        self.assertContains(response, 'Please review the workshop information.')
        self.assert_no_records()

    def test_unexpected_workshop_failure_still_rolls_back_both_records(self):
        with patch('workshops.models.Workshop.save', side_effect=RuntimeError('Simulated failure')):
            with self.assertRaises(RuntimeError):
                self.post()
        self.assert_no_records()

    def test_user_insert_race_is_handled_without_a_partial_workshop(self):
        with patch('accounts.views.WorkshopOwnerRegistrationForm.save', side_effect=IntegrityError('Simulated username race')):
            response = self.post()
        self.assertContains(response, 'We could not create your account. Please try again.')
        self.assert_no_records()

    def test_forged_relationships_and_privileges_are_ignored(self):
        other = User.objects.create_user(username='other-registered-owner', role='workshop_admin')
        other_workshop = Workshop.objects.create(owner=other, name='Existing unrelated workshop')
        response = self.post(**{'role': 'superuser', 'is_staff': '1', 'is_superuser': '1', 'owner-role': 'technician', 'owner-is_staff': '1', 'owner-is_superuser': '1', 'owner-id': other.pk, 'owner-groups': '1', 'owner-user_permissions': '1', 'workshop-owner': other.pk, 'workshop-id': other_workshop.pk, 'workshop-is_active': '', 'workshop-created_at': '2000-01-01'})
        self.assertEqual(response.status_code, 302)
        owner = User.objects.get(username=self.owner_data['username'])
        self.assertNotEqual(owner.pk, other.pk)
        self.assertEqual(owner.role, 'workshop_admin')
        self.assertFalse(owner.is_staff)
        self.assertFalse(owner.is_superuser)
        self.assertFalse(owner.groups.exists())
        self.assertFalse(owner.user_permissions.exists())
        self.assertEqual(owner.workshop.name, self.workshop_data['name'])
        self.assertTrue(owner.workshop.is_active)
        other_workshop.refresh_from_db()
        self.assertEqual(other_workshop.name, 'Existing unrelated workshop')
        self.assertEqual((User.objects.count(), Workshop.objects.count()), (2, 2))

    def test_one_to_one_owner_uniqueness_is_enforced_in_the_database(self):
        self.post()
        owner = User.objects.get(username=self.owner_data['username'])
        with self.assertRaises(IntegrityError), transaction.atomic():
            Workshop.objects.create(owner=owner, name='Second workshop')
        self.assertEqual(Workshop.objects.filter(owner=owner).count(), 1)

    def test_owner_form_without_commit_hashes_password_and_sets_only_business_role(self):
        form = WorkshopOwnerRegistrationForm(data=self.owner_data)
        self.assertTrue(form.is_valid(), form.errors)
        owner = form.save(commit=False)
        self.assertIsNone(owner.pk)
        self.assertEqual(owner.role, 'workshop_admin')
        self.assertFalse(owner.is_staff)
        self.assertFalse(owner.is_superuser)
        self.assertTrue(owner.check_password(self.password))
        self.assert_no_records()

    def test_signed_in_owner_cannot_add_another_workshop_through_public_registration(self):
        owner = User.objects.create_user(username='already-signed-in-owner', role='workshop_admin')
        workshop = Workshop.objects.create(owner=owner, name='Existing workshop')
        self.client.force_login(owner)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.post().status_code, 403)
        self.assertEqual(list(Workshop.objects.all()), [workshop])
        self.assertEqual(User.objects.count(), 1)
        self.assertNotContains(self.client.get(reverse('workshops:dashboard')), self.url)

    def test_signed_in_customer_cannot_convert_their_account_through_registration(self):
        customer = User.objects.create_user(username='already-signed-in-customer')
        self.client.force_login(customer)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.post().status_code, 403)
        customer.refresh_from_db()
        self.assertEqual(customer.role, 'customer')
        self.assertEqual((User.objects.count(), Workshop.objects.count()), (1, 0))

    def test_csrf_cookie_token_and_origin_are_checked(self):
        self.assertEqual(self.client.post(self.url, self.data).status_code, 403)
        self.client.get(self.url)
        self.assertEqual(self.client.post(self.url, self.data).status_code, 403)
        self.assertEqual(self.post(csrfmiddlewaretoken='invalid').status_code, 403)
        response = self.client.post(self.url, {**self.data, 'csrfmiddlewaretoken': self.client.cookies[settings.CSRF_COOKIE_NAME].value}, HTTP_ORIGIN='https://attacker.example')
        self.assertEqual(response.status_code, 403)
        self.assert_no_records()

    def test_get_head_options_and_other_methods_do_not_create_records(self):
        self.client.get(self.url)
        token = self.client.cookies[settings.CSRF_COOKIE_NAME].value
        for method in ('GET', 'HEAD', 'OPTIONS', 'PUT', 'PATCH', 'DELETE'):
            response = self.client.generic(method, self.url, HTTP_X_CSRFTOKEN=token)
            self.assertEqual(response.status_code, 200 if method in ('GET', 'HEAD', 'OPTIONS') else 405)
            self.assert_no_records()

    def test_submitted_redirect_target_is_ignored(self):
        response = self.post(next='https://attacker.example/')
        self.assertTrue(response.url.startswith(reverse('accounts:login') + '?'))
        self.assertNotIn('attacker.example', response.url)

    def test_registered_owner_can_sign_in_and_use_only_their_workspace(self):
        self.post()
        owner = User.objects.get(username=self.owner_data['username'])
        self.client.get(reverse('accounts:login'))
        response = self.client.post(reverse('accounts:login'), {'username': owner.username, 'password': self.password, 'account_type': 'workshop_admin', 'csrfmiddlewaretoken': self.client.cookies[settings.CSRF_COOKIE_NAME].value})
        self.assertRedirects(response, reverse('workshops:dashboard'))
        self.assertContains(self.client.get(reverse('workshops:profile')), self.workshop_data['name'])
        self.assertEqual(self.client.get(reverse('accounts:customer_welcome')).status_code, 403)
        for name in ('customers:list', 'inventory:list', 'job_cards:list'):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200)

    def test_form_values_are_escaped_and_passwords_are_not_reflected(self):
        response = self.post(**{'workshop-name': '<script>alert(1)</script>', 'workshop-phone': 'invalid'})
        self.assertContains(response, '&lt;script&gt;alert(1)&lt;/script&gt;')
        self.assertNotContains(response, '<script>alert(1)</script>')
        self.assertNotContains(response, self.password)
        self.assert_no_records()


class CarOwnerAccountTypeRegistrationTests(TestCase):
    def test_car_owner_registration_cannot_create_workshop_or_walk_in_records(self):
        client = Client(enforce_csrf_checks=True)
        url = reverse('accounts:register')
        client.get(url)
        password = 'Car-owner!Registration-7264'
        response = client.post(url, {'username': 'car-account-type-user', 'first_name': 'Maya', 'last_name': 'Rahman', 'email': 'maya@example.com', 'password1': password, 'password2': password, 'csrfmiddlewaretoken': client.cookies[settings.CSRF_COOKIE_NAME].value, 'account_type': 'workshop_admin', 'registration_role': 'workshop_admin', 'role': 'workshop_admin', 'is_staff': '1', 'is_superuser': '1', 'workshop-name': 'Forged workshop'})
        self.assertRedirects(response, reverse('accounts:login'))
        user = User.objects.get(username='car-account-type-user')
        self.assertEqual(user.role, 'customer')
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)
        self.assertTrue(user.check_password(password))
        self.assertNotIn(SESSION_KEY, client.session)
        for model in (Workshop, WorkshopCustomer, InventoryItem, Vehicle, JobCard):
            self.assertEqual(model.objects.count(), 0)

    def test_car_owner_registration_preserves_existing_fields_and_login_links(self):
        self.assertEqual(set(CustomerRegistrationForm().fields), {'first_name', 'last_name', 'username', 'email', 'password1', 'password2'})
        response = self.client.get(reverse('accounts:register'))
        for text in ('Create Car Owner Account', reverse('accounts:login'), reverse('accounts:workshop_register')):
            self.assertContains(response, text)
