from datetime import timedelta
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import SESSION_KEY
from django.db import connection
from django.test import Client, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import resolve, reverse
from django.utils import timezone

from customers.models import WorkshopCustomer
from inventory.models import InventoryItem
from job_cards.models import JobCard
from vehicles.models import Vehicle
from workshops.models import Workshop

from .models import User
from .views import CustomerDashboardView


class CustomerDashboardTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.password = 'Dashboard!Account-Clockwork-7264'
        cls.customer = User.objects.create_user(username='dashboard-car-owner', password=cls.password, first_name='Maya', last_name='Rahman', email='car-owner@example.com')
        cls.other = User.objects.create_user(username='different-car-owner', first_name='Other customer', email=cls.customer.email)
        cls.admins = [User.objects.create_user(username=f'dashboard-admin-{number}', role='workshop_admin') for number in (1, 2)]
        cls.workshops = [Workshop.objects.create(owner=owner, name=f'Workshop {number}', description='Private workshop description') for number, owner in enumerate(cls.admins, 1)]
        cls.records = [WorkshopCustomer.objects.create(workshop=workshop, account=cls.customer, full_name='Workshop-only customer identity', phone='+8801712345678', email=cls.customer.email, notes='PRIVATE-CUSTOMER-NOTES', address='PRIVATE-CUSTOMER-ADDRESS') for workshop in cls.workshops]
        # Matching names, phone numbers, and email addresses must never create account links.
        cls.other_record = WorkshopCustomer.objects.create(workshop=cls.workshops[0], account=cls.other, full_name='Maya Rahman', phone='+8801712345678', email=cls.customer.email)
        cls.unlinked = WorkshopCustomer.objects.create(workshop=cls.workshops[1], full_name='Maya Rahman', phone='+8801712345678', email=cls.customer.email)
        cls.vehicles = [Vehicle.objects.create(workshop=record.workshop, customer=record, make=make, model=model, registration_number=registration, year=year) for record, make, model, registration, year in (
            (cls.records[0], 'Toyota', 'Corolla', 'DHAKA-OWN-101', 2021),
            (cls.records[1], 'Honda', 'Civic', 'DHAKA-OWN-202', None),
        )]
        cls.other_vehicle = Vehicle.objects.create(workshop=cls.workshops[0], customer=cls.other_record, make='PRIVATE-OTHER-MAKE', model='Other model', registration_number='PRIVATE-OTHER-REG')
        cls.unlinked_vehicle = Vehicle.objects.create(workshop=cls.workshops[1], customer=cls.unlinked, make='PRIVATE-UNLINKED-MAKE', model='Walk-in model', registration_number='PRIVATE-UNLINKED-REG')
        cls.active_jobs = [JobCard.objects.create(workshop=cls.workshops[0], customer=cls.records[0], vehicle=cls.vehicles[0], status=status, complaint=f'Customer concern: {status}', diagnosis='PRIVATE-DIAGNOSIS', work_description='PRIVATE-WORK-DESCRIPTION', notes='PRIVATE-JOB-NOTES') for status in (JobCard.Status.PENDING, JobCard.Status.DIAGNOSING, JobCard.Status.IN_PROGRESS)]
        cls.completed = JobCard.objects.create(workshop=cls.workshops[1], customer=cls.records[1], vehicle=cls.vehicles[1], status='completed', complaint='Completed service concern', completed_at=timezone.now() - timedelta(days=1))
        cls.other_job = JobCard.objects.create(workshop=cls.workshops[0], customer=cls.other_record, vehicle=cls.other_vehicle, complaint='PRIVATE-OTHER-COMPLAINT')
        cls.unlinked_job = JobCard.objects.create(workshop=cls.workshops[1], customer=cls.unlinked, vehicle=cls.unlinked_vehicle, complaint='PRIVATE-UNLINKED-COMPLAINT')

    def setUp(self):
        self.url = reverse('customer_portal:dashboard')
        self.client.force_login(self.customer)

    def context(self, **parameters):
        return self.client.get(self.url, parameters).context

    def job_references(self, context):
        return {row['reference'] for page in ('active_page', 'history_page') for row in context[page]}

    def test_route_and_customer_access_use_shared_components(self):
        response = self.client.get(self.url)
        self.assertEqual(self.url, '/customer/dashboard/')
        self.assertIs(resolve(self.url).func.view_class, CustomerDashboardView)
        self.assertEqual(response.status_code, 200)
        for template in ('accounts/customer_dashboard.html', 'base.html', 'components/sidebar.html', 'components/navbar.html'):
            self.assertTemplateUsed(response, template)
        for text in ('Welcome back, Maya', 'My Vehicles', 'Active Repairs', 'Repair Progress', 'Service History', 'Recent Activity', 'css/customer_dashboard.css', 'css/workshopos.css', 'vendor/bootstrap/bootstrap.min.css'):
            self.assertContains(response, text)
        self.assertIn('no-store', response['Cache-Control'])
        self.assertContains(response, f'href="{self.url}" aria-current="page"')

    def test_anonymous_visitors_redirect_to_login(self):
        self.client.logout()
        self.assertRedirects(self.client.get(self.url), f'{reverse("accounts:login")}?next={self.url}', fetch_redirect_response=False)

    def test_other_roles_and_django_privileges_do_not_bypass_customer_permission(self):
        for role in (*[role for role in User.Role if role != User.Role.CUSTOMER], 'unknown-role'):
            user = User.objects.create_user(username=f'denied-{role}', role=role, is_staff=True, is_superuser=True)
            self.client.force_login(user)
            with patch('accounts.views.dashboard_context') as query:
                self.assertEqual(self.client.get(self.url).status_code, 403)
                query.assert_not_called()

    def test_role_changes_revoke_access(self):
        User.objects.filter(pk=self.customer.pk).update(role='technician')
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_inactive_login_accounts_cannot_use_dashboard(self):
        User.objects.filter(pk=self.customer.pk).update(is_active=False)
        self.assertRedirects(self.client.get(self.url), f'{reverse("accounts:login")}?next={self.url}', fetch_redirect_response=False)

    def test_car_owner_login_goes_directly_to_dashboard_and_preserves_safe_next(self):
        for target, expected in (
            ('', self.url), (f'{self.url}?vehicles_page=2', f'{self.url}?vehicles_page=2'),
            (reverse('ui_preview'), self.url), (reverse('accounts:customer_welcome'), self.url),
            (f'https://attacker.example{self.url}', self.url),
        ):
            self.client.logout()
            response = self.client.post(reverse('accounts:login'), {'username': self.customer.username, 'password': self.password, 'account_type': 'customer', 'next': target})
            self.assertRedirects(response, expected)
            self.assertEqual(self.client.session[SESSION_KEY], str(self.customer.pk))

    def test_legacy_welcome_stays_authorized_and_links_to_dashboard_without_a_loop(self):
        response = self.client.get(reverse('accounts:customer_welcome'))
        self.assertContains(response, f'href="{self.url}"')
        self.assertContains(response, 'Open your dashboard')
        self.assertEqual(self.client.get(self.url, follow=True).redirect_chain, [])
        self.client.force_login(self.admins[0])
        self.assertEqual(self.client.get(reverse('accounts:customer_welcome')).status_code, 403)

    def test_heading_uses_first_name_or_username_and_escapes_it(self):
        User.objects.filter(pk=self.customer.pk).update(first_name='   ')
        self.assertContains(self.client.get(self.url), f'Welcome back, {self.customer.username}')
        User.objects.filter(pk=self.customer.pk).update(first_name='<script>unsafe</script>')
        response = self.client.get(self.url)
        self.assertContains(response, 'Welcome back, &lt;script&gt;unsafe&lt;/script&gt;')
        self.assertNotContains(response, '<script>unsafe</script>')

    def test_empty_account_shows_zero_counts_and_all_empty_states(self):
        empty = User.objects.create_user(username='empty-customer', first_name='New')
        self.client.force_login(empty)
        response = self.client.get(self.url)
        self.assertEqual(response.context['summary'], {'vehicles': 0, 'active': 0, 'completed': 0, 'workshops': 0})
        self.assertFalse(response.context['has_customer_records'])
        for text in ('No workshop records linked yet', 'No vehicles yet', 'No active repairs', 'No completed services yet', 'No recent activity'):
            self.assertContains(response, text)
        self.assertEqual(WorkshopCustomer.objects.filter(account=empty).count(), 0)

    def test_linked_account_without_vehicles_has_no_unlinked_account_notice(self):
        empty = User.objects.create_user(username='linked-without-vehicles')
        WorkshopCustomer.objects.create(workshop=self.workshops[0], account=empty, full_name='Linked only', phone='01712345678')
        self.client.force_login(empty)
        response = self.client.get(self.url)
        self.assertTrue(response.context['has_customer_records'])
        self.assertNotContains(response, 'No workshop records linked yet')
        self.assertContains(response, 'No vehicles yet')
        self.assertEqual(response.context['summary']['workshops'], 1)

    def test_vehicles_at_multiple_workshops_and_optional_year_render(self):
        response = self.client.get(self.url)
        self.assertEqual(response.context['summary']['vehicles'], 2)
        for text in ('Toyota Corolla', 'Honda Civic', 'DHAKA-OWN-101', 'DHAKA-OWN-202', '2021', 'Year not recorded', 'Workshop 1', 'Workshop 2'):
            self.assertContains(response, text)

    def test_status_counts_include_all_three_active_statuses_and_only_completed_history(self):
        context = self.context()
        self.assertEqual(context['summary'], {'vehicles': 2, 'active': 3, 'completed': 1, 'workshops': 2})
        self.assertEqual({row['status'] for row in context['active_page']}, {'pending', 'diagnosing', 'in_progress'})
        self.assertEqual([row['reference'] for row in context['history_page']], [self.completed.reference])
        self.assertEqual(context['repair_statuses'], JobCard.Status.choices)

    def test_only_current_progress_is_highlighted_without_invented_percentages(self):
        response = self.client.get(self.url)
        self.assertContains(response, 'aria-current="step"', count=3)
        for status in ('Pending', 'Diagnosing', 'In Progress'):
            self.assertContains(response, f'Current status: </span>{status}')
        self.assertNotContains(response, 'role="progressbar"')
        self.assertNotContains(response, '100%')
        self.assertNotContains(response, '50%')

    def test_active_complaint_summary_and_actual_estimate_render(self):
        estimate = timezone.now() + timedelta(days=2)
        JobCard.objects.filter(pk=self.active_jobs[0].pk).update(estimated_completion=estimate)
        response = self.client.get(self.url)
        self.assertContains(response, self.active_jobs[0].complaint)
        self.assertContains(response, f'datetime="{estimate.isoformat()}"')
        self.assertContains(response, 'Not set')
        self.assertContains(response, 'UTC')

    def test_long_complaints_are_summarized(self):
        JobCard.objects.filter(pk=self.active_jobs[0].pk).update(complaint='Concern ' * 100)
        response = self.client.get(self.url)
        self.assertContains(response, 'Concern Concern')
        self.assertNotContains(response, 'Concern ' * 100)

    def test_other_customer_and_unlinked_records_with_matching_identity_are_excluded(self):
        response = self.client.get(self.url)
        for text in ('PRIVATE-OTHER', 'PRIVATE-UNLINKED', self.other_job.reference, self.unlinked_job.reference):
            self.assertNotContains(response, text)
        self.assertEqual(self.job_references(response.context), {job.reference for job in (*self.active_jobs, self.completed)})

    def test_record_selection_parameters_cannot_change_the_account_scope(self):
        context = self.context(account=self.other.pk, account_id=self.other.pk, customer=self.other_record.pk, customer_id=self.other_record.pk, workshop=self.workshops[1].pk, pk=self.other_job.pk, user_id=self.other.pk)
        self.assertEqual(context['summary'], {'vehicles': 2, 'active': 3, 'completed': 1, 'workshops': 2})
        self.assertNotIn(self.other_job.reference, self.job_references(context))
        self.assertEqual({row['registration_number'] for row in context['vehicle_page']}, {vehicle.registration_number for vehicle in self.vehicles})

    def test_customer_records_in_one_workshop_are_not_merged_by_name_or_phone(self):
        WorkshopCustomer.objects.create(workshop=self.workshops[0], account=self.customer, full_name='Maya Rahman', phone='01712345678')
        context = self.context()
        self.assertEqual(context['summary']['workshops'], 2)
        self.assertEqual(context['summary']['vehicles'], 2)
        self.assertEqual(context['summary']['active'], 3)

    def test_same_registration_at_different_workshops_remains_separate_vehicle_records(self):
        Vehicle.objects.filter(pk=self.vehicles[1].pk).update(registration_number=self.vehicles[0].registration_number)
        self.assertEqual(self.context()['summary']['vehicles'], 2)

    def test_mismatched_workshop_vehicle_records_are_excluded(self):
        # Bulk writes let these tests model inconsistent records created outside normal saves.
        invalid, = Vehicle.objects.bulk_create([Vehicle(workshop=self.workshops[1], customer=self.records[0], make='PRIVATE-MISMATCH', model='Invalid', registration_number='PRIVATE-MISMATCH-REG')])
        invalid_job, = JobCard.objects.bulk_create([JobCard(workshop=self.workshops[0], customer=self.records[0], vehicle=invalid, complaint='PRIVATE-MISMATCH-COMPLAINT')])
        response = self.client.get(self.url)
        self.assertEqual(response.context['summary']['vehicles'], 2)
        self.assertEqual(response.context['summary']['active'], 3)
        self.assertNotContains(response, 'PRIVATE-MISMATCH')
        self.assertNotContains(response, invalid_job.reference)

    def test_inconsistent_job_relationships_cannot_expose_vehicles_or_workshops(self):
        for workshop, customer, vehicle in (
            (self.workshops[1], self.records[0], self.vehicles[0]),
            (self.workshops[0], self.records[0], self.other_vehicle),
            (self.workshops[0], self.other_record, self.vehicles[0]),
            (self.workshops[0], self.records[0], self.vehicles[1]),
        ):
            job, = JobCard.objects.bulk_create([JobCard(workshop=workshop, customer=customer, vehicle=vehicle, complaint='PRIVATE-INCONSISTENT-JOB')])
            response = self.client.get(self.url)
            self.assertNotContains(response, job.reference)
            self.assertNotContains(response, 'PRIVATE-INCONSISTENT-JOB')
            self.assertEqual(response.context['summary']['active'], 3)

    def test_workshop_internal_fields_are_absent_from_html_context_and_queries(self):
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(self.url)
        for text in ('PRIVATE-CUSTOMER-NOTES', 'PRIVATE-CUSTOMER-ADDRESS', 'PRIVATE-DIAGNOSIS', 'PRIVATE-WORK-DESCRIPTION', 'PRIVATE-JOB-NOTES', 'Workshop-only customer identity', 'Private workshop description', self.customer.email):
            self.assertNotContains(response, text)
        for key in ('active_page', 'history_page', 'recent_activity'):
            for row in response.context[key]:
                self.assertIsInstance(row, dict)
                self.assertFalse({'diagnosis', 'notes', 'work_description', 'customer', 'account', 'phone', 'email'} & row.keys())
        for query in queries:
            if 'FROM "job_cards_jobcard"' in query['sql']:
                self.assertNotIn('"diagnosis"', query['sql'])
                self.assertNotIn('"notes"', query['sql'])
                self.assertNotIn('"work_description"', query['sql'])

    def test_approved_customer_fields_remain_html_escaped(self):
        Workshop.objects.filter(pk=self.workshops[0].pk).update(name='<script>workshop</script>')
        Vehicle.objects.filter(pk=self.vehicles[0].pk).update(make='<script>vehicle</script>')
        JobCard.objects.filter(pk=self.active_jobs[0].pk).update(complaint='<script>complaint</script>')
        response = self.client.get(self.url)
        for value in ('workshop', 'vehicle', 'complaint'):
            self.assertNotContains(response, f'<script>{value}</script>')
            self.assertContains(response, f'&lt;script&gt;{value}&lt;/script&gt;')

    def test_no_dashboard_links_lead_to_workshop_admin_pages(self):
        response = self.client.get(self.url)
        for name, args in (('workshops:profile', []), ('customers:list', []), ('inventory:list', []), ('vehicles:detail', [self.vehicles[0].pk]), ('job_cards:detail', [self.active_jobs[0].pk]), ('job_cards:edit', [self.active_jobs[0].pk])):
            self.assertNotContains(response, f'href="{reverse(name, args=args)}"')
        self.assertContains(response, f'href="{self.url}#my-vehicles"')
        self.assertContains(response, f'href="{self.url}#active-repairs"')
        self.assertContains(response, 'name="csrfmiddlewaretoken"')

    def test_completed_job_without_completion_date_does_not_invent_one(self):
        JobCard.objects.filter(pk=self.completed.pk).update(completed_at=None)
        response = self.client.get(self.url)
        self.assertContains(response, 'Not recorded')
        self.assertEqual(response.context['history_page'][0]['completed_at'], None)

    def test_reopening_a_job_moves_it_from_history_back_to_active_repairs(self):
        self.completed.status = JobCard.Status.DIAGNOSING
        self.completed.save(update_fields=['status'])
        context = self.context()
        self.assertEqual(context['summary']['active'], 4)
        self.assertEqual(context['summary']['completed'], 0)
        self.assertEqual(len(context['history_page']), 0)
        self.assertTrue(all(row['completed_at'] is None for row in context['active_page']))

    def test_service_history_uses_recorded_completion_order(self):
        recent = JobCard.objects.create(workshop=self.workshops[0], customer=self.records[0], vehicle=self.vehicles[0], status='completed', complaint='Recent completed job')
        self.assertEqual([row['reference'] for row in self.context()['history_page']], [recent.reference, self.completed.reference])

    def test_inactive_workshops_do_not_hide_linked_service_history(self):
        Workshop.objects.filter(pk=self.workshops[1].pk).update(is_active=False)
        response = self.client.get(self.url)
        self.assertContains(response, self.completed.reference)
        self.assertEqual(response.context['summary']['completed'], 1)

    def test_recent_activity_is_ordered_by_latest_created_or_updated_time(self):
        now = timezone.now()
        JobCard.objects.filter(pk=self.active_jobs[0].pk).update(created_at=now - timedelta(days=10), updated_at=now + timedelta(hours=2))
        JobCard.objects.filter(pk=self.completed.pk).update(created_at=now + timedelta(hours=1), updated_at=now - timedelta(days=1))
        rows = self.context()['recent_activity']
        self.assertEqual([row['reference'] for row in rows[:2]], [self.active_jobs[0].reference, self.completed.reference])
        self.assertEqual(rows[0]['activity_at'], now + timedelta(hours=2))
        self.assertEqual(rows[1]['activity_at'], now + timedelta(hours=1))

    def test_all_dashboard_requests_are_read_only(self):
        models = (User, Workshop, WorkshopCustomer, Vehicle, JobCard, InventoryItem)
        before = [list(model.objects.order_by('pk').values()) for model in models]
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.customer)
        # force_login updates last_login; snapshot again before testing dashboard requests.
        before[0] = list(User.objects.order_by('pk').values())
        client.get(reverse('accounts:login'))
        token = client.cookies[settings.CSRF_COOKIE_NAME].value
        for method in ('GET', 'HEAD', 'OPTIONS', 'POST', 'PUT', 'PATCH', 'DELETE'):
            response = client.generic(method, self.url, HTTP_X_CSRFTOKEN=token)
            self.assertEqual(response.status_code, 200 if method in ('GET', 'HEAD', 'OPTIONS') else 405)
        self.assertEqual([list(model.objects.order_by('pk').values()) for model in models], before)

    def test_vehicle_repair_and_history_pagination_remain_scoped(self):
        for number in range(7):
            Vehicle.objects.create(workshop=self.workshops[0], customer=self.records[0], make='Paginated', model=f'Vehicle {number}', registration_number=f'PAGE-{number}')
            for status in ('pending', 'completed'):
                JobCard.objects.create(workshop=self.workshops[0], customer=self.records[0], vehicle=self.vehicles[0], status=status, complaint=f'Page {number} {status}')
        response = self.client.get(self.url, {'vehicles_page': 2, 'repairs_page': 2, 'history_page': 2, 'account_id': self.other.pk})
        self.assertEqual(response.context['summary'], {'vehicles': 9, 'active': 10, 'completed': 8, 'workshops': 2})
        self.assertEqual([response.context[key].number for key in ('vehicle_page', 'active_page', 'history_page')], [2, 2, 2])
        self.assertEqual(len(response.context['vehicle_page']), 3)
        self.assertEqual(len(response.context['active_page']), 4)
        self.assertEqual(len(response.context['history_page']), 3)
        self.assertEqual(len(response.context['recent_activity']), 5)
        self.assertNotContains(response, 'account_id=')
        self.assertContains(response, '#my-vehicles')
        self.assertContains(response, '#active-repairs')
        self.assertContains(response, '#service-history')
        self.assertNotContains(response, self.other_job.reference)

    def test_invalid_page_numbers_are_handled_without_unscoped_queries(self):
        for value in ('invalid', '0', '-1', '9999999999999999999999'):
            response = self.client.get(self.url, {key: value for key in ('vehicles_page', 'repairs_page', 'history_page')})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.context['summary']['active'], 3)
            self.assertNotContains(response, self.other_job.reference)

    def test_query_count_is_bounded_when_more_linked_records_exist(self):
        with CaptureQueriesContext(connection) as initial:
            self.client.get(self.url)
        for number in range(12):
            vehicle = Vehicle.objects.create(workshop=self.workshops[0], customer=self.records[0], make='Extra', model='Vehicle', registration_number=f'EXTRA-{number}')
            JobCard.objects.create(workshop=self.workshops[0], customer=self.records[0], vehicle=vehicle, complaint='Additional linked job')
        with CaptureQueriesContext(connection) as expanded:
            response = self.client.get(self.url)
        self.assertEqual(len(initial), len(expanded))
        # Personal garage and linked workshop pages each add a count and a bounded fetch.
        self.assertLessEqual(len(expanded), 22)
        self.assertEqual(len(response.context['vehicle_page']), 6)
        self.assertEqual(len(response.context['active_page']), 4)
        self.assertEqual(len(response.context['recent_activity']), 5)
