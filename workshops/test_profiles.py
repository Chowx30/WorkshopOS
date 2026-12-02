from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import resolve, reverse

from .forms import WorkshopForm
from .models import Workshop
from .views import MyWorkshopView, WorkshopEditView


User = get_user_model()


class WorkshopFormTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(
            username='profile-form-owner', role=User.Role.WORKSHOP_ADMIN,
        )
        cls.workshop = Workshop.objects.create(name='Form workshop', owner=cls.owner)

    def test_form_accepts_exactly_the_profile_fields(self):
        self.assertEqual(
            tuple(WorkshopForm().fields),
            ('name', 'description', 'phone', 'email', 'address', 'area', 'city'),
        )

    def test_optional_fields_can_be_blank(self):
        form = WorkshopForm(data={'name': 'Updated workshop'}, instance=self.workshop)

        self.assertTrue(form.is_valid(), form.errors)

    def test_name_cannot_be_empty_or_only_whitespace(self):
        for name in ('', '   ', '\t\n'):
            with self.subTest(name=name):
                form = WorkshopForm(data={'name': name}, instance=self.workshop)

                self.assertFalse(form.is_valid())
                self.assertIn('name', form.errors)

    def test_model_email_and_length_validation_are_preserved(self):
        for field, value in (
            ('email', 'not-an-email'), ('name', 'x' * 256), ('phone', 'x' * 33),
            ('area', 'x' * 101), ('city', 'x' * 101),
        ):
            with self.subTest(field=field):
                form = WorkshopForm(
                    data={'name': 'Valid name', field: value}, instance=self.workshop,
                )

                self.assertFalse(form.is_valid())
                self.assertIn(field, form.errors)

    def test_existing_workshop_names_are_allowed(self):
        other_owner = User.objects.create_user(
            username='other-profile-form-owner', role=User.Role.WORKSHOP_ADMIN,
        )
        Workshop.objects.create(name='Shared name', owner=other_owner)
        form = WorkshopForm(data={'name': 'Shared name'}, instance=self.workshop)

        self.assertTrue(form.is_valid(), form.errors)


class WorkshopProfileTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(
            username='profile-owner', role=User.Role.WORKSHOP_ADMIN,
        )
        cls.other_owner = User.objects.create_user(
            username='other-profile-owner', role=User.Role.WORKSHOP_ADMIN,
        )
        cls.second_owner = User.objects.create_user(
            username='inactive-profile-owner', role=User.Role.WORKSHOP_ADMIN,
        )
        cls.workshop = Workshop.objects.create(
            name='Northside Auto', owner=cls.owner,
            description='Repairs and maintenance.', phone='+880 1712-345678',
            email='service@example.com', address='12 Main Road\nGround floor',
            area='Mirpur', city='Dhaka',
        )
        cls.second_workshop = Workshop.objects.create(
            name='Riverside Auto', owner=cls.second_owner, is_active=False,
        )
        cls.other_workshop = Workshop.objects.create(
            name='Other private workshop', owner=cls.other_owner,
            description='Private workshop information.',
        )
        cls.other_roles = {
            role: User.objects.create_user(username=f'profile-{role}', role=role)
            for role in (*[role for role in User.Role if role != User.Role.WORKSHOP_ADMIN], 'unknown')
        }

    def setUp(self):
        # Exercise real CSRF checks rather than the test client's permissive default.
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(self.owner)
        self.profile_url = reverse('workshops:profile')
        self.edit_url = reverse('workshops:edit')
        self.data = {
            'name': 'Northside Auto Updated',
            'description': 'Updated repair and maintenance services.',
            'phone': '+880 1812-345678', 'email': 'updated@example.com',
            'address': '25 New Road\nFirst floor', 'area': 'Uttara', 'city': 'Dhaka',
        }

    def csrf_token(self):
        return self.client.cookies[settings.CSRF_COOKIE_NAME].value

    def post_profile(self, url=None, **overrides):
        # The profile supplies a CSRF token for any authorized workshop admin.
        self.client.get(self.profile_url)
        return self.client.post(url or self.edit_url, {
            **self.data, 'csrfmiddlewaretoken': self.csrf_token(), **overrides,
        })

    def workshop_snapshot(self):
        # Compare persisted values, including timestamps, to detect unintended writes.
        return list(Workshop.objects.order_by('pk').values())

    def test_url_routes_resolve_to_the_expected_views(self):
        for url, expected, view in (
            (self.profile_url, '/workshops/', MyWorkshopView),
            (self.edit_url, '/workshops/edit/', WorkshopEditView),
        ):
            with self.subTest(url=url):
                self.assertEqual(url, expected)
                self.assertIs(resolve(url).func.view_class, view)

    def test_profile_shows_only_the_owned_workshop(self):
        response = self.client.get(self.profile_url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['workshop'], self.workshop)
        self.assertNotIn('workshops', response.context)
        self.assertContains(response, self.workshop.name)
        self.assertNotContains(response, self.second_workshop.name)
        self.assertNotContains(response, self.other_workshop.name)
        self.assertNotContains(response, self.other_workshop.description)
        self.assertTemplateUsed(response, 'workshops/workshop_detail.html')
        self.assertContains(response, 'My Workshop')
        self.assertNotContains(response, 'All workshops')
        self.assertNotContains(response, '<select')

    def test_profile_ignores_submitted_owner_and_workshop_ids(self):
        response = self.client.get(self.profile_url, {
            'owner': self.other_owner.pk, 'owner_id': self.other_owner.pk,
            'pk': self.other_workshop.pk, 'workshop_id': self.other_workshop.pk,
        })

        self.assertEqual(response.context['workshop'], self.workshop)
        self.assertNotContains(response, self.other_workshop.name)

    def test_admin_without_a_workshop_sees_non_editable_message_on_both_pages(self):
        owner = User.objects.create_user(username='empty-owner', role=User.Role.WORKSHOP_ADMIN)
        self.client.force_login(owner)
        before = self.workshop_snapshot()

        for url in (self.profile_url, self.edit_url):
            with self.subTest(url=url):
                response = self.client.get(url)

                self.assertContains(response, 'Workshop not configured')
                self.assertTemplateUsed(response, 'workshops/workshop_not_configured.html')
                self.assertNotContains(response, self.workshop.name)
                self.assertNotContains(response, 'name="name"')
                self.assertNotContains(response, 'Save changes')
                self.assertNotContains(response, f'href="{self.edit_url}"')
                self.assertNotIn('form', response.context)
                self.assertIn('no-store', response.headers['Cache-Control'])
        self.assertEqual(self.workshop_snapshot(), before)

    def test_detail_renders_the_owned_profile(self):
        response = self.client.get(self.profile_url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['workshop'], self.workshop)
        self.assertTemplateUsed(response, 'workshops/workshop_detail.html')
        for field in ('name', 'description', 'phone', 'email', 'area', 'city'):
            with self.subTest(field=field):
                self.assertContains(response, getattr(self.workshop, field))
        self.assertContains(response, '12 Main Road<br>Ground floor')
        self.assertContains(response, 'Active')
        self.assertContains(response, f'href="{self.edit_url}"')

    def test_each_admin_sees_their_own_workshop_at_the_same_urls(self):
        for owner, workshop in ((self.owner, self.workshop), (self.other_owner, self.other_workshop)):
            self.client.force_login(owner)
            for url in (self.profile_url, self.edit_url):
                with self.subTest(owner=owner.pk, url=url):
                    response = self.client.get(url)

                    self.assertEqual(response.context['workshop'], workshop)
                    self.assertContains(response, workshop.name)
                    if url == self.edit_url:
                        self.assertEqual(response.context['form'].instance, workshop)

    def test_empty_optional_details_have_readable_placeholders(self):
        self.client.force_login(self.second_owner)
        response = self.client.get(self.profile_url)

        self.assertContains(response, 'Inactive')
        self.assertContains(response, 'Not added')
        self.assertContains(response, 'No description added yet.')

    def test_edit_renders_only_editable_fields_with_csrf(self):
        response = self.client.get(self.edit_url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'workshops/workshop_form.html')
        self.assertContains(response, 'name="csrfmiddlewaretoken"')
        self.assertContains(response, f'action="{self.edit_url}"')
        for field in self.data:
            with self.subTest(field=field):
                self.assertContains(response, f'name="{field}"')
        for field in ('owner', 'is_active', 'created_at', 'updated_at'):
            with self.subTest(field=field):
                self.assertNotContains(response, f'name="{field}"')

    def test_pages_reuse_the_shared_shell_and_private_cache_headers(self):
        for url in (self.profile_url, self.edit_url):
            with self.subTest(url=url):
                response = self.client.get(url)

                self.assertTemplateUsed(response, 'base.html')
                self.assertTemplateUsed(response, 'components/sidebar.html')
                self.assertTemplateUsed(response, 'components/navbar.html')
                self.assertContains(response, 'css/workshopos.css')
                self.assertContains(response, 'css/workshops.css')
                self.assertContains(response, 'vendor/bootstrap/bootstrap.min.css')
                self.assertContains(response, f'href="{self.profile_url}" aria-current="page"')
                self.assertIn('no-store', response.headers['Cache-Control'])

    def test_existing_workshop_preview_links_to_workshops(self):
        response = self.client.get(reverse('ui_preview'))

        self.assertContains(response, f'href="{self.profile_url}"')
        self.assertContains(response, '<span>My Workshop</span>')

    def test_customer_navigation_does_not_show_the_workshop_link(self):
        self.client.force_login(self.other_roles[User.Role.CUSTOMER])

        response = self.client.get(reverse('accounts:customer_welcome'))

        self.assertNotContains(response, f'href="{self.profile_url}"')

    def test_successful_edit_persists_and_displays_a_one_time_message(self):
        created_at = self.workshop.created_at
        old_updated_at = self.workshop.updated_at

        response = self.post_profile()

        # Inspect the first detail response ourselves so its one-time message is not consumed.
        self.assertRedirects(response, self.profile_url, fetch_redirect_response=False)
        self.workshop.refresh_from_db()
        for field, value in self.data.items():
            with self.subTest(field=field):
                self.assertEqual(getattr(self.workshop, field), value)
        self.assertEqual(self.workshop.owner, self.owner)
        self.assertTrue(self.workshop.is_active)
        self.assertEqual(self.workshop.created_at, created_at)
        self.assertGreater(self.workshop.updated_at, old_updated_at)
        self.assertEqual(Workshop.objects.count(), 3)
        detail = self.client.get(self.profile_url)
        self.assertContains(detail, WorkshopEditView.success_message)
        self.assertContains(detail, 'alert-success')
        self.assertNotContains(self.client.get(self.profile_url), WorkshopEditView.success_message)

    def test_forged_owner_status_timestamps_and_redirect_are_ignored(self):
        created_at = self.workshop.created_at

        response = self.post_profile(
            owner=self.other_owner.pk, owner_id=self.other_owner.pk, is_active='',
            pk=self.other_workshop.pk, id=self.other_workshop.pk, workshop_id=self.other_workshop.pk,
            created_at='2000-01-01T00:00:00Z', updated_at='2000-01-01T00:00:00Z',
            is_staff='True', is_superuser='1', next='https://attacker.example/',
        )

        self.assertRedirects(response, self.profile_url)
        self.workshop.refresh_from_db()
        self.owner.refresh_from_db()
        self.assertEqual(self.workshop.owner, self.owner)
        self.assertTrue(self.workshop.is_active)
        self.assertEqual(self.workshop.created_at, created_at)
        self.assertGreater(self.workshop.updated_at, created_at)
        self.assertFalse(self.owner.is_staff)
        self.assertFalse(self.owner.is_superuser)
        self.other_workshop.refresh_from_db()
        self.assertEqual(self.other_workshop.name, 'Other private workshop')

    def test_edit_query_parameters_cannot_select_another_workshop(self):
        url = f'{self.edit_url}?owner={self.other_owner.pk}&pk={self.other_workshop.pk}'
        other_before = Workshop.objects.filter(pk=self.other_workshop.pk).values().get()
        response = self.client.get(url)

        self.assertEqual(response.context['form'].instance, self.workshop)
        self.assertNotContains(response, self.other_workshop.name)

        response = self.post_profile(url=url)

        self.assertRedirects(response, self.profile_url)
        self.workshop.refresh_from_db()
        self.assertEqual(self.workshop.name, self.data['name'])
        self.assertEqual(Workshop.objects.filter(pk=self.other_workshop.pk).values().get(), other_before)

    def test_editing_an_inactive_workshop_preserves_its_status(self):
        self.client.force_login(self.second_owner)
        response = self.post_profile(
            url=self.edit_url, is_active='True',
        )

        self.assertEqual(response.status_code, 302)
        self.second_workshop.refresh_from_db()
        self.assertFalse(self.second_workshop.is_active)

    def test_invalid_submissions_show_errors_and_do_not_save(self):
        before = self.workshop_snapshot()
        for field, value in (
            ('name', ''), ('name', '   '), ('email', 'invalid-email'),
            ('name', 'x' * 256), ('phone', 'x' * 33), ('area', 'x' * 101), ('city', 'x' * 101),
        ):
            with self.subTest(field=field, value=value):
                response = self.post_profile(**{field: value})

                self.assertEqual(response.status_code, 200)
                self.assertIn(field, response.context['form'].errors)
                self.assertContains(response, 'Please correct the errors below.')
                self.assertContains(response, 'alert-danger')
                self.assertNotContains(response, WorkshopEditView.success_message)
                self.assertEqual(self.workshop_snapshot(), before)

    def test_invalid_submission_preserves_other_entered_values(self):
        response = self.post_profile(email='invalid-email')

        self.assertContains(response, self.data['name'])
        self.assertContains(response, self.data['description'])
        self.assertContains(response, 'invalid-email')
        self.assertContains(response, 'aria-invalid="true"')

    def test_blank_optional_details_can_be_saved(self):
        response = self.post_profile(**dict.fromkeys(
            ('description', 'phone', 'email', 'address', 'area', 'city'), '',
        ))

        self.assertRedirects(response, self.profile_url)
        self.workshop.refresh_from_db()
        for field in ('description', 'phone', 'email', 'address', 'area', 'city'):
            self.assertEqual(getattr(self.workshop, field), '')

    def test_complete_model_validation_rechecks_the_excluded_owner(self):
        original_is_valid = WorkshopForm.is_valid

        def revoke_role_after_form_validation(form):
            valid = original_is_valid(form)
            # Simulate an owner role changing after the request passed its access check.
            User.objects.filter(pk=self.owner.pk).update(role=User.Role.CUSTOMER)
            return valid

        before = self.workshop_snapshot()
        with patch.object(WorkshopForm, 'is_valid', revoke_role_after_form_validation):
            response = self.post_profile()

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['form'].non_field_errors())
        self.assertContains(response, 'Please correct the errors below.')
        self.assertEqual(self.workshop_snapshot(), before)

    def test_anonymous_safe_requests_redirect_to_login(self):
        self.client.logout()
        for url in (self.profile_url, self.edit_url):
            for method in ('get', 'head', 'options'):
                with self.subTest(url=url, method=method):
                    response = getattr(self.client, method)(url)

                    self.assertRedirects(
                        response, f'{reverse("accounts:login")}?next={url}',
                        fetch_redirect_response=False,
                    )

    def test_anonymous_post_with_valid_csrf_redirects_without_saving(self):
        self.client.logout()
        self.client.get(reverse('accounts:login'))
        before = self.workshop_snapshot()

        response = self.client.post(self.edit_url, {
            **self.data, 'csrfmiddlewaretoken': self.csrf_token(),
        })

        self.assertRedirects(
            response, f'{reverse("accounts:login")}?next={self.edit_url}',
            fetch_redirect_response=False,
        )
        self.assertEqual(self.workshop_snapshot(), before)

    def test_customers_deferred_and_unknown_roles_receive_403(self):
        before = self.workshop_snapshot()
        for role, user in self.other_roles.items():
            self.client.force_login(user)
            self.client.get(reverse('accounts:login'))
            for url in (self.profile_url, self.edit_url):
                for method in ('get', 'head', 'options', 'post'):
                    with self.subTest(role=role, url=url, method=method):
                        response = getattr(self.client, method)(
                            url, HTTP_X_CSRFTOKEN=self.csrf_token(),
                        )

                        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.workshop_snapshot(), before)

    def test_django_admin_flags_do_not_bypass_the_business_role(self):
        customer = self.other_roles[User.Role.CUSTOMER]
        User.objects.filter(pk=customer.pk).update(is_staff=True, is_superuser=True)
        self.client.force_login(customer)

        for url in (self.profile_url, self.edit_url):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 403)

    def test_role_change_revokes_access_on_the_next_request(self):
        self.assertEqual(self.client.get(self.profile_url).status_code, 200)
        User.objects.filter(pk=self.owner.pk).update(role=User.Role.TECHNICIAN)

        self.assertEqual(self.client.get(self.profile_url).status_code, 403)
        self.assertEqual(self.client.get(self.edit_url).status_code, 403)

    def test_numeric_detail_and_edit_routes_are_unavailable(self):
        for pk in (self.workshop.pk, self.other_workshop.pk):
            for url in (f'/workshops/{pk}/', f'/workshops/{pk}/edit/'):
                for method in ('get', 'head'):
                    with self.subTest(url=url, method=method):
                        response = getattr(self.client, method)(url)

                        self.assertEqual(response.status_code, 404)
                        if method == 'get':
                            self.assertNotContains(response, self.other_workshop.name, status_code=404)

    def test_cross_workshop_post_returns_404_without_modifying_records(self):
        before = self.workshop_snapshot()

        response = self.post_profile(
            url=f'/workshops/{self.other_workshop.pk}/edit/', owner=self.owner.pk,
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.workshop_snapshot(), before)

    def test_admin_without_a_workshop_cannot_create_one_by_posting(self):
        owner = User.objects.create_user(username='unconfigured-admin', role=User.Role.WORKSHOP_ADMIN)
        self.client.force_login(owner)
        before = self.workshop_snapshot()

        response = self.post_profile(owner=self.other_owner.pk, pk=self.other_workshop.pk)

        self.assertContains(response, 'Workshop not configured')
        self.assertNotContains(response, 'Save changes')
        self.assertNotIn('form', response.context)
        self.assertEqual(self.workshop_snapshot(), before)
        self.assertFalse(Workshop.objects.filter(owner=owner).exists())

    def test_admin_without_a_workshop_cannot_select_another_using_query_parameters(self):
        owner = User.objects.create_user(username='unconfigured-selector', role=User.Role.WORKSHOP_ADMIN)
        self.client.force_login(owner)

        for url in (self.profile_url, self.edit_url):
            with self.subTest(url=url):
                response = self.client.get(url, {'owner': self.other_owner.pk, 'pk': self.other_workshop.pk})

                self.assertContains(response, 'Workshop not configured')
                self.assertNotContains(response, self.other_workshop.name)

    def test_safe_methods_never_modify_workshop_records(self):
        before = self.workshop_snapshot()
        for url in (self.profile_url, self.edit_url):
            for method in ('get', 'head', 'options'):
                with self.subTest(url=url, method=method):
                    response = getattr(self.client, method)(url, {'name': 'Unwanted update'})

                    self.assertEqual(response.status_code, 200)
        self.assertEqual(self.workshop_snapshot(), before)

    def test_read_only_pages_reject_posts_and_edit_rejects_other_write_methods(self):
        self.client.get(self.edit_url)
        before = self.workshop_snapshot()
        for url, methods in (
            (self.profile_url, ('post',)),
            (self.edit_url, ('put', 'patch', 'delete')),
        ):
            for method in methods:
                with self.subTest(url=url, method=method):
                    response = getattr(self.client, method)(url, HTTP_X_CSRFTOKEN=self.csrf_token())

                    self.assertEqual(response.status_code, 405)
        self.assertEqual(self.workshop_snapshot(), before)

    def test_unconfigured_admin_cannot_use_unsupported_write_methods(self):
        owner = User.objects.create_user(username='unconfigured-methods', role=User.Role.WORKSHOP_ADMIN)
        self.client.force_login(owner)
        self.client.get(self.profile_url)
        before = self.workshop_snapshot()

        for url, methods in (
            (self.profile_url, ('post', 'put', 'patch', 'delete')),
            (self.edit_url, ('put', 'patch', 'delete')),
        ):
            for method in methods:
                with self.subTest(url=url, method=method):
                    response = getattr(self.client, method)(url, HTTP_X_CSRFTOKEN=self.csrf_token())

                    self.assertEqual(response.status_code, 405)
        self.assertEqual(self.workshop_snapshot(), before)

    def test_edit_rejects_missing_csrf_cookie_and_token(self):
        before = self.workshop_snapshot()

        response = self.client.post(self.edit_url, self.data)

        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.workshop_snapshot(), before)

    def test_unconfigured_admin_post_still_requires_csrf(self):
        owner = User.objects.create_user(username='unconfigured-csrf', role=User.Role.WORKSHOP_ADMIN)
        self.client.force_login(owner)
        before = self.workshop_snapshot()

        response = self.client.post(self.edit_url, self.data)

        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.workshop_snapshot(), before)

    def test_edit_rejects_missing_and_invalid_csrf_tokens(self):
        self.client.get(self.edit_url)
        before = self.workshop_snapshot()
        for token in (None, 'invalid-token'):
            with self.subTest(token=token):
                data = self.data.copy()
                if token is not None:
                    data['csrfmiddlewaretoken'] = token
                response = self.client.post(self.edit_url, data)

                self.assertEqual(response.status_code, 403)
                self.assertEqual(self.workshop_snapshot(), before)

    def test_edit_rejects_cross_origin_submissions(self):
        self.client.get(self.edit_url)
        before = self.workshop_snapshot()

        response = self.client.post(self.edit_url, {
            **self.data, 'csrfmiddlewaretoken': self.csrf_token(),
        }, HTTP_ORIGIN='https://attacker.example')

        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.workshop_snapshot(), before)

    def test_profile_text_is_escaped_on_all_pages(self):
        Workshop.objects.filter(pk=self.workshop.pk).update(
            name='<script>alert("name")</script>',
            description='<script>alert("description")</script>',
        )
        for url in (self.profile_url, self.edit_url):
            with self.subTest(url=url):
                response = self.client.get(url)

                self.assertContains(response, '&lt;script&gt;')
                self.assertNotContains(response, '<script>alert(')
