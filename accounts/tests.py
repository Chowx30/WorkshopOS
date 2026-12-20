from unittest.mock import patch
from urllib.parse import urlencode

from django.contrib import admin
from django.conf import settings
from django.contrib.auth import BACKEND_SESSION_KEY, HASH_SESSION_KEY, SESSION_KEY
from django.contrib.auth.models import AnonymousUser
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django.contrib.auth.forms import ReadOnlyPasswordHashField
from django.contrib.auth.views import LoginView, LogoutView
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.db import IntegrityError
from django.test import Client, RequestFactory, SimpleTestCase, TestCase
from django.urls import resolve, reverse

from .forms import CustomerRegistrationForm, LoginForm
from .models import User
from .views import CustomerRegistrationView, CustomerWelcomeView


# Verify authentication safeguards without creating or migrating a test database.
class UserSecurityTests(SimpleTestCase):
    def test_password_uses_django_hashing(self):
        user = User(username='password-check')
        password = 'WorkshopOS-test-password-2026'

        user.set_password(password)

        self.assertNotEqual(user.password, password)
        self.assertTrue(user.check_password(password))
        self.assertFalse(user.check_password('incorrect-password'))

    def test_business_roles_do_not_grant_admin_privileges(self):
        for role in User.Role:
            with self.subTest(role=role):
                user = User(username='role-check', role=role)

                self.assertFalse(user.is_staff)
                self.assertFalse(user.is_superuser)

    def test_admin_forms_preserve_password_handling(self):
        request = RequestFactory().get('/admin/accounts/user/')
        request.user = User(is_staff=True, is_superuser=True)
        user_admin = admin.site._registry[User]

        add_form = user_admin.get_form(request)
        change_form = user_admin.get_form(request, obj=User(username='admin-check'))

        self.assertIs(add_form._meta.model, User)
        self.assertTrue({'role', 'password1', 'password2'} <= add_form.base_fields.keys())
        self.assertIs(change_form._meta.model, User)
        self.assertIn('role', change_form.base_fields)
        self.assertIsInstance(change_form.base_fields['password'], ReadOnlyPasswordHashField)


class AuthenticationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.password = 'WorkshopOS-auth-test-password-2026'
        cls.user = User.objects.create_user(
            username='workshop-tester', password=cls.password, role=User.Role.WORKSHOP_ADMIN,
        )

    def setUp(self):
        # Enforce real CSRF checks rather than the test client's permissive default.
        self.client = Client(enforce_csrf_checks=True)
        self.login_url = reverse('accounts:login')
        self.logout_url = reverse('accounts:logout')
        self.dashboard_url = reverse('workshops:dashboard')

    def csrf_token(self, client=None):
        client = client or self.client
        return client.cookies[settings.CSRF_COOKIE_NAME].value

    def login(self, client=None, secure=False, **overrides):
        client = client or self.client
        client.get(self.login_url, secure=secure)
        data = {
            'username': self.user.username,
            'password': self.password,
            'csrfmiddlewaretoken': self.csrf_token(client),
        }
        data.update(overrides)
        return client.post(
            self.login_url, data, secure=secure,
            HTTP_ORIGIN=f'{"https" if secure else "http"}://testserver',
        )

    def test_routes_use_django_authentication_views(self):
        self.assertEqual(self.login_url, '/accounts/login/')
        self.assertEqual(self.logout_url, '/accounts/logout/')
        self.assertTrue(issubclass(resolve(self.login_url).func.view_class, LoginView))
        self.assertIs(resolve(self.logout_url).func.view_class, LogoutView)
        self.assertTrue(issubclass(LoginForm, AuthenticationForm))

    def test_login_page_is_public_and_has_no_workshop_navigation(self):
        response = self.client.get(self.login_url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'base_auth.html')
        self.assertContains(response, 'name="csrfmiddlewaretoken"')
        self.assertContains(response, 'autocomplete="username"')
        self.assertContains(response, 'autocomplete="current-password"')
        self.assertNotContains(response, 'id="workshopSidebar"')
        self.assertNotContains(response, 'app-topbar')
        self.assertIn('no-store', response.headers['Cache-Control'])

    def test_valid_login_uses_existing_user_and_persists_database_session(self):
        response = self.login()

        self.assertRedirects(response, self.dashboard_url)
        session = self.client.session
        self.assertEqual(session[SESSION_KEY], str(self.user.pk))
        self.assertEqual(session[BACKEND_SESSION_KEY], 'django.contrib.auth.backends.ModelBackend')
        self.assertEqual(session[HASH_SESSION_KEY], self.user.get_session_auth_hash())
        self.assertNotIn(self.password, str(dict(session)))
        self.assertTrue(Session.objects.filter(session_key=session.session_key).exists())
        self.user.refresh_from_db()
        self.assertIsNotNone(self.user.last_login)
        dashboard = self.client.get(self.dashboard_url)
        self.assertIsInstance(dashboard.wsgi_request.user, User)
        self.assertEqual(dashboard.wsgi_request.user.pk, self.user.pk)
        self.assertIn('no-store', dashboard.headers['Cache-Control'])

    def test_wrong_password_shows_error_without_echoing_password(self):
        response = self.login(password='incorrect-secret')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Please enter a correct username and password.')
        self.assertContains(response, 'role="alert"')
        self.assertContains(response, self.user.username)
        self.assertNotContains(response, 'incorrect-secret')
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_unknown_username_is_rejected(self):
        response = self.login(username='unknown-user')

        self.assertContains(response, 'Please enter a correct username and password.')
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_inactive_user_cannot_log_in(self):
        self.user.is_active = False
        self.user.save(update_fields=['is_active'])

        response = self.login()

        self.assertEqual(response.status_code, 200)
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_required_fields_show_errors(self):
        response = self.login(username='', password='')

        self.assertEqual(response.status_code, 200)
        self.assertFormError(response.context['form'], 'username', 'This field is required.')
        self.assertFormError(response.context['form'], 'password', 'This field is required.')
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_anonymous_requests_cannot_access_workshop_dashboard(self):
        self.client.get(self.login_url)
        for method in ('get', 'post'):
            with self.subTest(method=method):
                response = getattr(self.client, method)(
                    self.dashboard_url, HTTP_X_CSRFTOKEN=self.csrf_token(),
                )
                self.assertRedirects(
                    response, f'{self.login_url}?next={self.dashboard_url}',
                    fetch_redirect_response=False,
                )

    def test_safe_local_next_redirect_is_preserved(self):
        destination = f'{self.dashboard_url}?source=login'

        response = self.login(next=destination)

        self.assertRedirects(response, destination)

    def test_login_page_preserves_only_safe_next_targets(self):
        safe = self.client.get(self.login_url, {'next': self.dashboard_url})
        unsafe = self.client.get(self.login_url, {'next': 'https://attacker.example/'})

        self.assertContains(safe, f'name="next" value="{self.dashboard_url}"')
        self.assertNotContains(unsafe, 'attacker.example')

    def test_unsafe_login_redirects_fall_back_to_workshop_dashboard(self):
        for destination in (
            'https://attacker.example/', '//attacker.example/',
            'http://testserver.attacker.example/', 'javascript:alert(1)',
            'https://testserver@attacker.example/',
        ):
            with self.subTest(destination=destination):
                client = Client(enforce_csrf_checks=True)
                response = self.login(client=client, next=destination)
                self.assertRedirects(response, self.dashboard_url, fetch_redirect_response=False)

    def test_https_login_cannot_redirect_to_http(self):
        response = self.login(secure=True, next=f'http://testserver{self.dashboard_url}')

        self.assertRedirects(response, self.dashboard_url, fetch_redirect_response=False)

    def test_login_rotates_session_key_and_csrf_token(self):
        session = self.client.session
        session['auth-test-marker'] = 'preserved'
        session.save()
        original_key = session.session_key
        self.client.get(self.login_url)
        original_token = self.csrf_token()

        self.login()

        self.assertNotEqual(self.client.session.session_key, original_key)
        self.assertNotEqual(self.csrf_token(), original_token)
        self.assertEqual(self.client.session['auth-test-marker'], 'preserved')
        self.assertFalse(Session.objects.filter(session_key=original_key).exists())

    def test_login_rejects_missing_csrf_token(self):
        self.client.get(self.login_url)
        response = self.client.post(self.login_url, {
            'username': self.user.username, 'password': self.password,
        })

        self.assertEqual(response.status_code, 403)
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_login_rejects_incorrect_csrf_token(self):
        response = self.login(csrfmiddlewaretoken='invalid-token')

        self.assertEqual(response.status_code, 403)
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_login_rejects_cross_origin_request(self):
        self.client.get(self.login_url)
        response = self.client.post(self.login_url, {
            'username': self.user.username,
            'password': self.password,
            'csrfmiddlewaretoken': self.csrf_token(),
        }, HTTP_ORIGIN='https://attacker.example')

        self.assertEqual(response.status_code, 403)
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_dashboard_has_csrf_protected_post_logout_control(self):
        self.login()
        response = self.client.get(self.dashboard_url)

        self.assertContains(response, f'<form method="post" action="{self.logout_url}"')
        self.assertContains(response, 'name="csrfmiddlewaretoken"')
        self.assertContains(response, '>Log out</button>')

    def test_post_logout_deletes_session_and_blocks_cookie_replay(self):
        self.login()
        old_key = self.client.session.session_key
        session = self.client.session
        session['private-marker'] = 'must-be-removed'
        session.save()

        response = self.client.post(self.logout_url, {'csrfmiddlewaretoken': self.csrf_token()})

        self.assertRedirects(response, self.login_url)
        self.assertFalse(Session.objects.filter(session_key=old_key).exists())
        self.assertEqual(SessionStore(session_key=old_key).load(), {})
        self.assertEqual(dict(self.client.session), {})
        replay = Client()
        replay.cookies[settings.SESSION_COOKIE_NAME] = old_key
        self.assertRedirects(
            replay.get(self.dashboard_url), f'{self.login_url}?next={self.dashboard_url}',
            fetch_redirect_response=False,
        )

    def test_logout_requires_post_and_preserves_session_on_other_methods(self):
        self.login()
        for method in ('GET', 'HEAD', 'PUT', 'PATCH', 'DELETE'):
            with self.subTest(method=method):
                response = self.client.generic(
                    method, self.logout_url, HTTP_X_CSRFTOKEN=self.csrf_token(),
                )
                self.assertEqual(response.status_code, 405)
                self.assertEqual(self.client.session[SESSION_KEY], str(self.user.pk))

    def test_logout_rejects_missing_csrf_token_without_ending_session(self):
        self.login()

        response = self.client.post(self.logout_url)

        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.session[SESSION_KEY], str(self.user.pk))

    def test_logout_rejects_incorrect_csrf_token_without_ending_session(self):
        self.login()

        response = self.client.post(self.logout_url, {'csrfmiddlewaretoken': 'invalid-token'})

        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.session[SESSION_KEY], str(self.user.pk))

    def test_logout_rejects_unsafe_redirect(self):
        self.login()
        response = self.client.post(self.logout_url, {
            'csrfmiddlewaretoken': self.csrf_token(), 'next': 'https://attacker.example/',
        })

        self.assertRedirects(response, self.login_url)
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_password_change_invalidates_authenticated_session(self):
        self.login()
        self.user.set_password('changed-test-password-2026')
        self.user.save(update_fields=['password'])

        response = self.client.get(self.dashboard_url)

        self.assertRedirects(response, f'{self.login_url}?next={self.dashboard_url}')
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_customer_welcome_uses_login_session_and_is_protected_after_logout(self):
        self.user.role = User.Role.CUSTOMER
        self.user.save(update_fields=['role'])
        welcome_url = reverse('accounts:customer_welcome')
        response = self.login(next=welcome_url)
        self.assertRedirects(response, reverse('customer_portal:dashboard'))
        self.assertEqual(self.client.get(welcome_url).status_code, 200)

        self.client.post(self.logout_url, {'csrfmiddlewaretoken': self.csrf_token()})

        self.assertRedirects(
            self.client.get(welcome_url), f'{self.login_url}?next={welcome_url}',
            fetch_redirect_response=False,
        )


class CustomerRegistrationTests(TestCase):
    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.register_url = reverse('accounts:register')
        self.login_url = reverse('accounts:login')
        self.password = 'Violet!River-Clockwork-7264'
        self.data = {
            'username': 'newcustomer',
            'first_name': 'Nadia',
            'last_name': 'Rahman',
            'email': 'nadia@example.com',
            'password1': self.password,
            'password2': self.password,
        }

    def csrf_token(self):
        return self.client.cookies[settings.CSRF_COOKIE_NAME].value

    def register(self, follow=False, **overrides):
        # Exercise the public POST through CSRF middleware and the real creation form.
        self.client.get(self.register_url)
        data = {**self.data, 'csrfmiddlewaretoken': self.csrf_token(), **overrides}
        return self.client.post(self.register_url, data, follow=follow)

    def assert_customer_privileges(self, user):
        self.assertEqual(user.role, User.Role.CUSTOMER)
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)

    def test_registration_page_is_public_and_uses_existing_authentication_layout(self):
        response = self.client.get(self.register_url)

        self.assertEqual(self.register_url, '/accounts/register/')
        self.assertIs(resolve(self.register_url).func.view_class, CustomerRegistrationView)
        self.assertTrue(issubclass(CustomerRegistrationForm, UserCreationForm))
        self.assertIs(response.context['form']._meta.model, User)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'accounts/register.html')
        self.assertTemplateUsed(response, 'accounts/login.html')
        self.assertTemplateUsed(response, 'base_auth.html')
        self.assertContains(response, 'name="csrfmiddlewaretoken"')
        self.assertNotContains(response, 'id="workshopSidebar"')
        self.assertIn('no-store', response.headers['Cache-Control'])
        self.assertEqual(set(response.context['form'].fields), set(self.data))
        self.assertEqual(User.objects.count(), 0)

    def test_login_page_links_to_customer_registration(self):
        response = self.client.get(self.login_url)

        self.assertContains(response, f'href="{self.register_url}"')

    def test_successful_registration_saves_customer_details(self):
        response = self.register()

        self.assertRedirects(response, self.login_url)
        self.assertEqual(User.objects.count(), 1)
        user = User.objects.get(username=self.data['username'])
        self.assertEqual(user.first_name, self.data['first_name'])
        self.assertEqual(user.last_name, self.data['last_name'])
        self.assertEqual(user.email, self.data['email'])
        self.assert_customer_privileges(user)
        self.assertTrue(user.is_active)
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_success_message_is_shown_once_on_login_page(self):
        response = self.register(follow=True)

        self.assertRedirects(response, self.login_url)
        self.assertContains(response, CustomerRegistrationView.success_message)
        self.assertContains(response, 'alert-success')
        self.assertContains(response, 'role="status"')
        self.assertNotContains(self.client.get(self.login_url), CustomerRegistrationView.success_message)

    def test_registration_hashes_password_and_never_renders_it(self):
        response = self.register(follow=True)
        user = User.objects.get(username=self.data['username'])

        self.assertNotEqual(user.password, self.password)
        self.assertTrue(user.check_password(self.password))
        self.assertFalse(user.check_password('incorrect-password'))
        self.assertNotContains(response, self.password)
        self.assertNotIn(self.password, str(dict(self.client.session)))

    def test_duplicate_username_is_rejected(self):
        self.register()

        response = self.register()

        self.assertEqual(response.status_code, 200)
        self.assertIn('username', response.context['form'].errors)
        self.assertContains(response, 'A user with that username already exists.')
        self.assertEqual(User.objects.count(), 1)

    def test_duplicate_username_with_different_case_is_rejected(self):
        self.register()

        response = self.register(username=self.data['username'].upper())

        self.assertEqual(response.status_code, 200)
        self.assertIn('username', response.context['form'].errors)
        self.assertEqual(User.objects.count(), 1)

    def test_username_conflict_during_save_returns_the_bound_form(self):
        save = CustomerRegistrationForm.save

        def register_same_username(form):
            User.objects.create_user(username=form.cleaned_data['username'])
            return save(form)

        with patch.object(CustomerRegistrationForm, 'save', register_same_username):
            response = self.register()

        self.assertContains(response, 'A user with that username already exists.')
        self.assertContains(response, 'value="nadia@example.com"')
        self.assertNotContains(response, self.password)
        self.assertIn('username', response.context['form'].errors)
        self.assertEqual(User.objects.count(), 0)

    def test_registration_does_not_hide_an_unrelated_integrity_error(self):
        with patch.object(CustomerRegistrationForm, 'save', side_effect=IntegrityError('Unexpected database error')):
            with self.assertRaisesMessage(IntegrityError, 'Unexpected database error'):
                self.register()

    def test_invalid_username_is_rejected(self):
        response = self.register(username='invalid username!')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['form'].errors.as_data()['username'][0].code, 'invalid')
        self.assertEqual(User.objects.count(), 0)

    def test_invalid_email_is_rejected(self):
        response = self.register(email='not-an-email')

        self.assertEqual(response.status_code, 200)
        self.assertFormError(response.context['form'], 'email', 'Enter a valid email address.')
        self.assertEqual(User.objects.count(), 0)

    def test_all_six_fields_are_required(self):
        response = self.register(**dict.fromkeys(self.data, ''))

        self.assertEqual(response.status_code, 200)
        for name in self.data:
            with self.subTest(field=name):
                self.assertFormError(response.context['form'], name, 'This field is required.')
        self.assertEqual(User.objects.count(), 0)

    def test_mismatched_passwords_show_errors_without_saving(self):
        response = self.register(password2='Different!Password-7264')

        self.assertEqual(response.status_code, 200)
        self.assertIn('password2', response.context['form'].errors)
        self.assertContains(response, 'Please correct the errors below.')
        self.assertContains(response, 'role="alert"')
        self.assertNotContains(response, self.password)
        self.assertNotContains(response, 'Different!Password-7264')
        self.assertEqual(User.objects.count(), 0)

    def test_configured_password_validators_reject_weak_passwords(self):
        for password, error_code in (
            ('abc', 'password_too_short'),
            ('password', 'password_too_common'),
            ('2345789023457890', 'password_entirely_numeric'),
            (self.data['username'], 'password_too_similar'),
        ):
            with self.subTest(error_code=error_code):
                response = self.register(password1=password, password2=password)
                self.assertEqual(response.status_code, 200)
                errors = response.context['form'].errors.as_data()['password2']
                self.assertIn(error_code, [error.code for error in errors])
                self.assertEqual(User.objects.count(), 0)

    def test_submitted_roles_and_privilege_flags_cannot_escalate_access(self):
        roles = [role for role in User.Role if role != User.Role.CUSTOMER] + ['superuser']
        for index, role in enumerate(roles):
            with self.subTest(role=role):
                username = f'public-customer-{index}'
                response = self.register(
                    username=username, role=role, is_staff='True', is_superuser='1',
                    is_active='False',
                )
                self.assertRedirects(response, self.login_url)
                user = User.objects.get(username=username)
                self.assert_customer_privileges(user)
                self.assertTrue(user.is_active)

    def test_submitted_groups_and_permissions_are_ignored(self):
        from django.contrib.auth.models import Group, Permission
        from django.contrib.contenttypes.models import ContentType

        content_type = ContentType.objects.get_for_model(User)
        permission = Permission.objects.create(
            content_type=content_type, codename='change_user', name='Change user',
        )
        group = Group.objects.create(name='Privileged staff')
        group.permissions.add(permission)

        response = self.register(
            role=User.Role.WORKSHOP_ADMIN, is_staff='on', is_superuser='on',
            groups=[group.pk], user_permissions=[permission.pk],
        )

        self.assertRedirects(response, self.login_url)
        user = User.objects.get(username=self.data['username'])
        self.assert_customer_privileges(user)
        self.assertFalse(user.groups.exists())
        self.assertFalse(user.user_permissions.exists())

    def test_form_save_without_commit_still_hashes_password_and_forces_customer(self):
        instance = User(role=User.Role.WORKSHOP_ADMIN, is_staff=True, is_superuser=True)
        form = CustomerRegistrationForm(data=self.data, instance=instance)
        self.assertTrue(form.is_valid(), form.errors)

        user = form.save(commit=False)

        self.assertIsNone(user.pk)
        self.assert_customer_privileges(user)
        self.assertTrue(user.check_password(self.password))
        self.assertNotEqual(user.password, self.password)
        self.assertEqual(User.objects.count(), 0)

    def test_registration_rejects_missing_csrf_cookie_and_token(self):
        response = self.client.post(self.register_url, self.data)

        self.assertEqual(response.status_code, 403)
        self.assertEqual(User.objects.count(), 0)

    def test_registration_rejects_missing_csrf_token(self):
        self.client.get(self.register_url)

        response = self.client.post(self.register_url, self.data)

        self.assertEqual(response.status_code, 403)
        self.assertEqual(User.objects.count(), 0)

    def test_registration_rejects_incorrect_csrf_token(self):
        response = self.register(csrfmiddlewaretoken='invalid-token')

        self.assertEqual(response.status_code, 403)
        self.assertEqual(User.objects.count(), 0)

    def test_registration_rejects_cross_origin_post(self):
        self.client.get(self.register_url)
        response = self.client.post(self.register_url, {
            **self.data, 'csrfmiddlewaretoken': self.csrf_token(),
        }, HTTP_ORIGIN='https://attacker.example')

        self.assertEqual(response.status_code, 403)
        self.assertEqual(User.objects.count(), 0)

    def test_get_and_unsupported_methods_cannot_create_customers(self):
        self.client.get(self.register_url)
        for method in ('GET', 'PUT', 'PATCH', 'DELETE'):
            with self.subTest(method=method):
                response = self.client.generic(
                    method, self.register_url, HTTP_X_CSRFTOKEN=self.csrf_token(),
                )
                self.assertEqual(response.status_code, 200 if method == 'GET' else 405)
                self.assertEqual(User.objects.count(), 0)

    def test_registration_ignores_submitted_redirect_target(self):
        response = self.register(next='https://attacker.example/')

        self.assertRedirects(response, self.login_url)

    def test_registered_customer_can_log_in_using_existing_authentication_flow(self):
        self.register()
        self.client.get(self.login_url)

        response = self.client.post(self.login_url, {
            'username': self.data['username'],
            'password': self.password,
            'csrfmiddlewaretoken': self.csrf_token(),
        })

        self.assertRedirects(response, reverse('customer_portal:dashboard'))
        user = User.objects.get(username=self.data['username'])
        self.assertEqual(self.client.session[SESSION_KEY], str(user.pk))
        self.assert_customer_privileges(user)


# SimpleTestCase fails on any database access while rendering this static welcome page.
class CustomerWelcomeTests(SimpleTestCase):
    def setUp(self):
        self.url = reverse('accounts:customer_welcome')
        self.factory = RequestFactory()
        self.customer = User(username='customer-demo', first_name='Maya', last_name='Rahman')

    def render_welcome(self):
        request = self.factory.get(self.url)
        request.user = self.customer
        response = CustomerWelcomeView.as_view()(request)
        response.render()
        return response

    def test_anonymous_user_is_redirected_to_login(self):
        request = self.factory.get(self.url)
        request.user = AnonymousUser()

        response = CustomerWelcomeView.as_view()(request)

        self.assertRedirects(
            response, f'{reverse("accounts:login")}?next={self.url}',
            fetch_redirect_response=False,
        )

    def test_welcome_renders_shared_layout_without_database_queries(self):
        with self.assertTemplateUsed('base.html'):
            response = self.render_welcome()

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Welcome back, Maya Rahman')
        self.assertContains(response, 'Your customer account is ready.')
        self.assertContains(response, 'id="workshopSidebar"')
        self.assertContains(response, 'class="app-topbar"')
        self.assertContains(response, 'card workspace-card')
        self.assertIn('no-store', response.headers['Cache-Control'])

    def test_customer_navigation_links_to_dashboard_without_workshop_search(self):
        response = self.render_welcome()

        self.assertContains(response, 'Customer navigation')
        self.assertContains(response, f'href="{reverse("customer_portal:dashboard")}"')
        for label in (
            'Dashboard', 'My Vehicles', 'My Repairs', 'Service History', 'My Bookings',
            'Quotations', 'Invoices', 'Settings',
        ):
            with self.subTest(label=label):
                self.assertContains(response, f'<span>{label}</span>')
        self.assertContains(response, f'href="{reverse("customer_portal:bookings")}"')
        self.assertContains(response, f'href="{reverse("customer_portal:invoices")}"')
        self.assertNotContains(response, '<span>Messages</span>')
        self.assertNotContains(response, 'class="sidebar-link" type="button" disabled>')
        self.assertContains(response, reverse('quotations:list'))
        self.assertContains(response, reverse('workspace:settings'))
        self.assertNotContains(response, 'Search jobs, customers, vehicles, invoices...')
        self.assertNotContains(response, '<table')

    def test_welcome_falls_back_to_username_when_name_is_empty(self):
        self.customer.first_name = ''
        self.customer.last_name = ''

        response = self.render_welcome()

        self.assertContains(response, 'Welcome back, customer-demo')

    def test_welcome_includes_existing_csrf_protected_logout_control(self):
        response = self.render_welcome()

        self.assertContains(response, f'<form method="post" action="{reverse("accounts:logout")}"')
        self.assertContains(response, 'name="csrfmiddlewaretoken"')
        self.assertContains(response, '>Log out</button>')

    def test_welcome_rejects_post_requests(self):
        request = self.factory.post(self.url)
        request.user = self.customer

        response = CustomerWelcomeView.as_view()(request)

        self.assertEqual(response.status_code, 405)


class TwoRoleAuthenticationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.password = 'Two-role!Authentication-Test-7264'
        cls.users = {
            role: User.objects.create_user(
                username=f'role-{role}', password=cls.password, role=role,
            )
            for role in User.Role
        }

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.login_url = reverse('accounts:login')
        self.customer_url = reverse('customer_portal:dashboard')
        self.workshop_url = reverse('workshops:dashboard')
        self.deferred_roles = (
            User.Role.SERVICE_ADVISOR, User.Role.TECHNICIAN, User.Role.INVENTORY_BILLING,
        )

    def login(self, user_role, secure=False, query_next=None, **overrides):
        url = self.login_url
        if query_next is not None:
            url = f'{url}?{urlencode({"next": query_next})}'
        self.client.get(url, secure=secure)
        data = {
            'username': self.users[user_role].username,
            'password': self.password,
            'csrfmiddlewaretoken': self.client.cookies[settings.CSRF_COOKIE_NAME].value,
        }
        data.update(overrides)
        return self.client.post(
            url, data, secure=secure,
            HTTP_ORIGIN=f'{"https" if secure else "http"}://testserver',
        )

    def test_customer_login_redirects_to_customer_dashboard(self):
        response = self.login(User.Role.CUSTOMER)

        self.assertRedirects(response, self.customer_url)
        self.assertEqual(self.client.session[SESSION_KEY], str(self.users[User.Role.CUSTOMER].pk))

    def test_workshop_admin_login_redirects_to_dashboard_without_staff_privileges(self):
        user = self.users[User.Role.WORKSHOP_ADMIN]
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)

        response = self.login(User.Role.WORKSHOP_ADMIN)

        self.assertRedirects(response, self.workshop_url)
        self.assertEqual(self.client.session[SESSION_KEY], str(user.pk))

    def test_customer_cannot_access_workshop_dashboard(self):
        self.client.force_login(self.users[User.Role.CUSTOMER])

        response = self.client.get(self.workshop_url)

        self.assertEqual(response.status_code, 403)
        self.assertNotIn('Location', response.headers)

    def test_workshop_admin_cannot_access_customer_dashboard(self):
        self.client.force_login(self.users[User.Role.WORKSHOP_ADMIN])

        response = self.client.get(self.customer_url)

        self.assertEqual(response.status_code, 403)
        self.assertNotIn('Location', response.headers)

    def test_all_deferred_roles_cannot_access_either_destination(self):
        for role in self.deferred_roles:
            self.client.force_login(self.users[role])
            for url in (self.customer_url, self.workshop_url):
                with self.subTest(role=role, url=url):
                    self.assertEqual(self.client.get(url).status_code, 403)

    def test_deferred_roles_without_a_selector_are_rejected_before_login(self):
        for role in self.deferred_roles:
            with self.subTest(role=role):
                response = self.login(role)
                self.assertContains(response, 'Please enter a correct username and password.')
                self.assertNotIn('Location', response.headers)
                self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)
                self.assertIsNone(response.context['form'].get_user())
                self.assertFalse(Session.objects.exists())
                self.users[role].refresh_from_db()
                self.assertIsNone(self.users[role].last_login)

    def test_next_cannot_grant_deferred_roles_a_destination(self):
        for role in self.deferred_roles:
            for url in (self.customer_url, self.workshop_url):
                with self.subTest(role=role, url=url):
                    response = self.login(role, next=url)
                    self.assertContains(response, 'Please enter a correct username and password.')
                    self.assertNotIn('Location', response.headers)
                    self.assertFalse(Session.objects.exists())

    def test_safe_next_within_own_destination_preserves_query_string(self):
        for role, url in (
            (User.Role.CUSTOMER, self.customer_url),
            (User.Role.WORKSHOP_ADMIN, self.workshop_url),
        ):
            with self.subTest(role=role):
                target = f'{url}?source=login'
                self.assertRedirects(self.login(role, next=target), target)

    def test_opposite_role_next_falls_back_to_own_destination(self):
        for role, permitted, forbidden in (
            (User.Role.CUSTOMER, self.customer_url, self.workshop_url),
            (User.Role.WORKSHOP_ADMIN, self.workshop_url, self.customer_url),
        ):
            with self.subTest(role=role):
                response = self.login(role, next=f'{forbidden}?source=login')
                self.assertRedirects(response, permitted)
                self.assertEqual(self.client.get(forbidden).status_code, 403)

    def test_external_next_is_rejected_even_when_its_path_matches_permitted_page(self):
        for role, permitted in (
            (User.Role.CUSTOMER, self.customer_url),
            (User.Role.WORKSHOP_ADMIN, self.workshop_url),
        ):
            for target in (
                f'https://attacker.example{permitted}',
                f'//attacker.example{permitted}',
                f'http://testserver.attacker.example{permitted}',
                f'https://testserver@attacker.example{permitted}',
                '\\\\attacker.example' + permitted,
            ):
                with self.subTest(role=role, target=target):
                    self.assertRedirects(
                        self.login(role, next=target), permitted, fetch_redirect_response=False,
                    )

    def test_https_login_rejects_http_next_to_own_destination(self):
        for role, permitted in (
            (User.Role.CUSTOMER, self.customer_url),
            (User.Role.WORKSHOP_ADMIN, self.workshop_url),
        ):
            with self.subTest(role=role):
                response = self.login(role, secure=True, next=f'http://testserver{permitted}')
                self.assertRedirects(response, permitted, fetch_redirect_response=False)

    def test_safe_same_host_absolute_next_is_preserved(self):
        for role, permitted in (
            (User.Role.CUSTOMER, self.customer_url),
            (User.Role.WORKSHOP_ADMIN, self.workshop_url),
        ):
            with self.subTest(role=role):
                target = f'https://testserver{permitted}?source=login'
                response = self.login(role, secure=True, next=target)
                self.assertRedirects(response, target, fetch_redirect_response=False)

    def test_next_from_query_string_cannot_override_role_routing(self):
        for role, permitted, forbidden in (
            (User.Role.CUSTOMER, self.customer_url, self.workshop_url),
            (User.Role.WORKSHOP_ADMIN, self.workshop_url, self.customer_url),
        ):
            with self.subTest(role=role):
                self.assertRedirects(self.login(role, query_next=forbidden), permitted)
                target = f'{permitted}?source=bookmark'
                self.assertRedirects(self.login(role, query_next=target), target)

    def test_post_next_takes_precedence_over_query_string_next(self):
        target = f'{self.customer_url}?source=post'

        response = self.login(User.Role.CUSTOMER, query_next=self.workshop_url, next=target)

        self.assertRedirects(response, target)

    def test_submitted_role_and_privilege_flags_cannot_change_login_permissions(self):
        response = self.login(
            User.Role.CUSTOMER, role=User.Role.WORKSHOP_ADMIN, is_staff='True', is_superuser='1',
        )

        self.assertRedirects(response, self.customer_url)
        self.assertEqual(self.client.get(self.workshop_url, {'role': 'workshop_admin'}).status_code, 403)
        user = self.users[User.Role.CUSTOMER]
        user.refresh_from_db()
        self.assertEqual(user.role, User.Role.CUSTOMER)
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)

    def test_staff_and_superuser_flags_do_not_bypass_business_roles(self):
        for role, user in self.users.items():
            user.is_staff = True
            user.is_superuser = True
            user.save(update_fields=['is_staff', 'is_superuser'])
            self.client.force_login(user)
            for url, allowed_role in (
                (self.customer_url, User.Role.CUSTOMER),
                (self.workshop_url, User.Role.WORKSHOP_ADMIN),
            ):
                with self.subTest(role=role, url=url):
                    self.assertEqual(self.client.get(url).status_code, 200 if role == allowed_role else 403)

    def test_role_change_revokes_access_on_the_next_request(self):
        user = self.users[User.Role.CUSTOMER]
        self.client.force_login(user)
        self.assertEqual(self.client.get(self.customer_url).status_code, 200)

        User.objects.filter(pk=user.pk).update(role=User.Role.TECHNICIAN)

        self.assertEqual(self.client.get(self.customer_url).status_code, 403)
        self.assertEqual(self.client.get(self.workshop_url).status_code, 403)

    def test_anonymous_requests_to_both_destinations_redirect_to_login(self):
        self.client.get(self.login_url)
        csrf_token = self.client.cookies[settings.CSRF_COOKIE_NAME].value
        for url in (self.customer_url, self.workshop_url):
            for method in ('GET', 'HEAD', 'POST'):
                with self.subTest(url=url, method=method):
                    response = self.client.generic(method, url, HTTP_X_CSRFTOKEN=csrf_token)
                    self.assertRedirects(
                        response, f'{self.login_url}?next={url}', fetch_redirect_response=False,
                    )

    def test_role_checks_apply_to_head_options_and_post_requests(self):
        self.client.get(self.login_url)
        csrf_token = self.client.cookies[settings.CSRF_COOKIE_NAME].value
        for role, user in self.users.items():
            self.client.force_login(user)
            for url, allowed_role in (
                (self.customer_url, User.Role.CUSTOMER),
                (self.workshop_url, User.Role.WORKSHOP_ADMIN),
            ):
                if role == allowed_role:
                    continue
                for method in ('HEAD', 'OPTIONS', 'POST'):
                    with self.subTest(role=role, url=url, method=method):
                        response = self.client.generic(method, url, HTTP_X_CSRFTOKEN=csrf_token)
                        self.assertEqual(response.status_code, 403)

    def test_unknown_roles_fail_closed(self):
        user = self.users[User.Role.TECHNICIAN]
        user.role = 'unknown-role'
        user.save(update_fields=['role'])

        response = self.login(User.Role.TECHNICIAN, next=self.workshop_url)
        self.assertContains(response, 'Please enter a correct username and password.')
        self.assertFalse(Session.objects.exists())
        for url in (self.customer_url, self.workshop_url):
            self.assertRedirects(self.client.get(url), f'{self.login_url}?next={url}', fetch_redirect_response=False)
