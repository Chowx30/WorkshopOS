from datetime import timedelta
from urllib.parse import urlencode
from unittest.mock import patch

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import resolve, reverse
from django.utils import timezone

from accounts.models import User
from customers.models import WorkshopCustomer
from inventory.models import InventoryItem
from job_cards.models import JobCard
from vehicles.models import Vehicle

from .models import Workshop
from .views import WorkshopDashboardView


class WorkshopDashboardTests(TestCase):
    password = 'Workshop-Dashboard!7264'

    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(
            username='dashboard-owner', password=cls.password, role=User.Role.WORKSHOP_ADMIN, first_name='Nadia',
        )
        cls.other_owner = User.objects.create_user(username='other-dashboard-owner', role=User.Role.WORKSHOP_ADMIN)
        cls.empty_owner = User.objects.create_user(username='empty-dashboard-owner', role=User.Role.WORKSHOP_ADMIN)
        cls.car_owner = User.objects.create_user(username='dashboard-car-owner', password=cls.password)
        cls.workshop = Workshop.objects.create(owner=cls.owner, name='Harbor Auto Care')
        cls.other_workshop = Workshop.objects.create(owner=cls.other_owner, name='Private Workshop')
        cls.empty_workshop = Workshop.objects.create(owner=cls.empty_owner, name='Empty Workshop')
        cls.start = timezone.now().replace(microsecond=0) - timedelta(days=10)

        cls.customers = []
        for index in range(6):
            customer = WorkshopCustomer.objects.create(workshop=cls.workshop, full_name=f'Customer {index}', phone='01712345678')
            WorkshopCustomer.objects.filter(pk=customer.pk).update(created_at=cls.start + timedelta(days=index))
            cls.customers.append(customer)
        cls.vehicles = [
            Vehicle.objects.create(workshop=cls.workshop, customer=customer, registration_number=f'DHAKA-{index}', make='Toyota', model='Corolla')
            for index, customer in enumerate(cls.customers[:2])
        ]

        cls.jobs = []
        for index, status in enumerate(('pending', 'diagnosing', 'in_progress', 'completed', 'completed', 'pending')):
            job = JobCard.objects.create(workshop=cls.workshop, customer=cls.customers[0], vehicle=cls.vehicles[0], status=status, complaint='Service check')
            recorded_at = cls.start + timedelta(days=index)
            completed_at = recorded_at if status == JobCard.Status.COMPLETED else None
            JobCard.objects.filter(pk=job.pk).update(created_at=recorded_at, updated_at=recorded_at, completed_at=completed_at)
            cls.jobs.append(job)
        JobCard.objects.filter(pk=cls.jobs[0].pk).update(updated_at=cls.start + timedelta(days=8))
        JobCard.objects.filter(pk=cls.jobs[3].pk).update(completed_at=cls.start + timedelta(days=7))

        for index, (name, quantity, reorder_level) in enumerate((
            ('Empty filter', 0, 0), ('Empty spark plug', 0, 5), ('Low oil', 1, 2),
            ('Brake pads at threshold', 3, 3), ('Healthy belt', 4, 3),
        )):
            InventoryItem.objects.create(
                workshop=cls.workshop, part_name=name, part_number=f'DASH-{index}', quantity=quantity, reorder_level=reorder_level,
            )

        cls.foreign_customer = WorkshopCustomer.objects.create(workshop=cls.other_workshop, full_name='Private Customer', phone='01712345678')
        cls.foreign_vehicle = Vehicle.objects.create(
            workshop=cls.other_workshop, customer=cls.foreign_customer, registration_number='PRIVATE-REG', make='Private Make', model='Private Model',
        )
        cls.foreign_job = JobCard.objects.create(workshop=cls.other_workshop, customer=cls.foreign_customer, vehicle=cls.foreign_vehicle, complaint='Private job')
        InventoryItem.objects.create(workshop=cls.other_workshop, part_name='Private part', part_number='PRIVATE-PART', quantity=0)

    def setUp(self):
        self.url = reverse('workshops:dashboard')
        self.legacy_url = reverse('ui_preview')
        self.client.force_login(self.owner)

    def test_owner_dashboard_uses_shared_shell_and_owned_workshop(self):
        self.assertEqual(self.url, '/workshops/dashboard/')
        self.assertIs(resolve(self.url).func.view_class, WorkshopDashboardView)
        response = self.client.get(self.url)
        self.assertContains(response, 'Welcome back, Nadia')
        self.assertContains(response, self.workshop.name)
        for template in ('workshops/dashboard.html', 'base.html', 'components/sidebar.html', 'components/navbar.html'):
            self.assertTemplateUsed(response, template)
        self.assertIn('no-store', response.headers['Cache-Control'])
        self.assertNotContains(response, 'Foundation preview')

    def test_anonymous_users_redirect_to_login_on_both_urls(self):
        self.client.logout()
        for url in (self.url, self.legacy_url):
            destination = f"{reverse('accounts:login')}?{urlencode({'next': url}, safe='/')}"
            self.assertRedirects(self.client.get(url), destination, fetch_redirect_response=False)

    def test_car_owners_and_unsupported_roles_are_denied_before_dashboard_queries(self):
        users = [self.car_owner]
        users.extend(User.objects.create_user(username=f'dashboard-{role}', role=role) for role in (
            User.Role.SERVICE_ADVISOR, User.Role.TECHNICIAN, User.Role.INVENTORY_BILLING, 'unknown',
        ))
        with patch('workshops.views.workshop_dashboard_context') as queries:
            for user in users:
                self.client.force_login(user)
                for url in (self.url, self.legacy_url):
                    with self.subTest(role=user.role, url=url):
                        self.assertEqual(self.client.get(url).status_code, 403)
            queries.assert_not_called()

    def test_workshop_owner_login_redirects_to_dashboard(self):
        self.client.logout()
        response = self.client.post(reverse('accounts:login'), {
            'username': self.owner.username, 'password': self.password, 'account_type': User.Role.WORKSHOP_ADMIN,
        })
        self.assertRedirects(response, self.url)

    def test_car_owner_login_keeps_its_dashboard_when_given_workshop_next(self):
        self.client.logout()
        response = self.client.post(reverse('accounts:login'), {
            'username': self.car_owner.username, 'password': self.password, 'account_type': User.Role.CUSTOMER, 'next': self.url,
        })
        self.assertRedirects(response, reverse('customer_portal:dashboard'))

    def test_legacy_preview_redirects_once_and_safe_login_next_is_normalized(self):
        response = self.client.get(self.legacy_url, follow=True)
        self.assertEqual(response.redirect_chain, [(self.url, 302)])
        self.assertTemplateUsed(response, 'workshops/dashboard.html')
        self.client.logout()
        response = self.client.post(reverse('accounts:login'), {
            'username': self.owner.username, 'password': self.password, 'next': f'{self.legacy_url}?from=bookmark',
        })
        self.assertRedirects(response, f'{self.url}?from=bookmark')

    def test_overview_counts_and_status_distribution(self):
        context = self.client.get(self.url).context
        metrics = {label: count for label, count, _ in context['overview']}
        self.assertEqual(metrics, {
            'Customers': 6, 'Registered vehicles': 2, 'Active job cards': 4,
            'Completed job cards': 2, 'Inventory items': 5,
        })
        self.assertEqual(context['job_statuses'], [
            ('pending', 'Pending', 2), ('diagnosing', 'Diagnosing', 1),
            ('in_progress', 'In Progress', 1), ('completed', 'Completed', 2),
        ])

    def test_stock_categories_are_disjoint_and_alerts_use_existing_thresholds(self):
        response = self.client.get(self.url)
        context = response.context
        self.assertEqual(context['stock_counts'], {'total': 5, 'low_stock': 2, 'out_of_stock': 2})
        self.assertEqual(context['stock_alert_count'], 4)
        self.assertEqual(
            [(item.part_name, item.part_number, item.quantity, item.reorder_level, item.stock_status_code) for item in context['inventory_alerts']],
            [('Empty filter', 'DASH-0', 0, 0, 'out_of_stock'), ('Empty spark plug', 'DASH-1', 0, 5, 'out_of_stock'),
             ('Low oil', 'DASH-2', 1, 2, 'low_stock'), ('Brake pads at threshold', 'DASH-3', 3, 3, 'low_stock')],
        )
        self.assertContains(response, '2 low stock · 2 out of stock')
        self.assertNotContains(response, 'Healthy belt')

    def test_recent_records_are_limited_sorted_and_linked(self):
        response = self.client.get(self.url)
        recent_jobs = list(response.context['recent_jobs'])
        self.assertEqual(recent_jobs, [self.jobs[index] for index in (0, 3, 5, 4, 2)])
        self.assertEqual(recent_jobs[0].activity_at, self.start + timedelta(days=8))
        self.assertEqual(recent_jobs[1].activity_at, self.start + timedelta(days=7))
        self.assertEqual(list(response.context['recent_customers']), list(reversed(self.customers[1:])))
        for route, obj in (('job_cards:detail', self.jobs[0]), ('customers:detail', self.customers[-1])):
            self.assertContains(response, f'href="{reverse(route, args=[obj.pk])}"')

    def test_request_parameters_cannot_switch_workshop_or_expose_foreign_records(self):
        response = self.client.get(self.url, {'workshop': self.other_workshop.pk, 'workshop_id': self.other_workshop.pk, 'owner': self.other_owner.pk})
        self.assertEqual(response.context['workshop'], self.workshop)
        for text in (self.other_workshop.name, self.foreign_customer.full_name, self.foreign_vehicle.registration_number, self.foreign_job.reference, 'PRIVATE-PART'):
            self.assertNotContains(response, text)
        self.client.force_login(self.other_owner)
        response = self.client.get(self.url)
        self.assertEqual(response.context['workshop'], self.other_workshop)
        self.assertContains(response, self.foreign_vehicle.registration_number)
        self.assertNotContains(response, self.workshop.name)

    def test_inconsistent_jobs_and_vehicles_do_not_count_or_render(self):
        invalid_vehicle = Vehicle.objects.create(
            workshop=self.workshop, customer=self.customers[0], registration_number='MISMATCH-REG', make='Toyota', model='Yaris',
        )
        invalid_job = JobCard.objects.create(workshop=self.workshop, customer=self.customers[0], vehicle=self.vehicles[0], complaint='Service check')
        # Simulate inconsistent legacy records written outside model validation.
        Vehicle.objects.filter(pk=invalid_vehicle.pk).update(customer=self.foreign_customer)
        JobCard.objects.filter(pk=invalid_job.pk).update(vehicle=self.vehicles[1])
        response = self.client.get(self.url)
        metrics = {label: count for label, count, _ in response.context['overview']}
        self.assertEqual(metrics['Registered vehicles'], 2)
        self.assertEqual(metrics['Active job cards'], 4)
        self.assertNotContains(response, invalid_job.reference)

    def test_empty_workshop_has_zero_counts_and_disables_actions_with_prerequisites(self):
        self.client.force_login(self.empty_owner)
        response = self.client.get(self.url)
        self.assertContains(response, 'Welcome back, empty-dashboard-owner')
        self.assertTrue(all(count == 0 for _, count, _ in response.context['overview']))
        self.assertTrue(all(count == 0 for _, _, count in response.context['job_statuses']))
        for text in ('No customers yet.', 'No vehicles registered yet.', 'No job cards yet.', 'No inventory items yet.'):
            self.assertContains(response, text)
        for route in ('vehicles:add', 'job_cards:add'):
            self.assertNotContains(response, f'href="{reverse(route)}"')
        for route in ('customers:add', 'inventory:add'):
            self.assertContains(response, f'href="{reverse(route)}"')

    def test_healthy_stock_has_a_distinct_alert_empty_state(self):
        InventoryItem.objects.create(workshop=self.empty_workshop, part_name='Healthy stock', part_number='HEALTHY', quantity=1)
        self.client.force_login(self.empty_owner)
        response = self.client.get(self.url)
        self.assertContains(response, 'No low-stock or out-of-stock alerts.')
        self.assertNotContains(response, 'No inventory items yet.')

    def test_owner_without_a_workshop_gets_controlled_state(self):
        owner = User.objects.create_user(username='unconfigured-dashboard-owner', role=User.Role.WORKSHOP_ADMIN)
        self.client.force_login(owner)
        with patch('workshops.views.workshop_dashboard_context') as queries:
            response = self.client.get(self.url)
            self.assertContains(response, 'Workshop not configured')
            self.assertNotContains(response, 'Quick actions')
            queries.assert_not_called()

    def test_inactive_workshop_still_has_owner_access(self):
        Workshop.objects.filter(pk=self.workshop.pk).update(is_active=False)
        response = self.client.get(self.url)
        self.assertContains(response, self.workshop.name)
        self.assertEqual(response.context['job_statuses'][0], ('pending', 'Pending', 2))

    def test_sidebar_and_quick_actions_link_to_working_pages(self):
        response = self.client.get(self.url)
        self.assertContains(response, f'href="{self.url}" aria-current="page"')
        self.assertContains(response, f'<a class="dashboard-metric-label stretched-link" href="{reverse("vehicles:list")}">Registered vehicles</a>', html=True)
        for name in ('workshops:profile', 'customers:list', 'job_cards:list', 'inventory:list', 'vehicles:list',
                     'customers:add', 'vehicles:add', 'job_cards:add', 'inventory:add'):
            with self.subTest(name=name):
                url = reverse(name)
                self.assertContains(response, f'href="{url}"')
                target = self.client.get(url)
                self.assertEqual(target.status_code, 200)
                self.assertContains(target, f'href="{self.url}"')

    def test_vehicle_action_is_available_with_a_customer_even_without_a_vehicle(self):
        WorkshopCustomer.objects.create(workshop=self.empty_workshop, full_name='First Customer', phone='01712345678')
        self.client.force_login(self.empty_owner)
        response = self.client.get(self.url)
        self.assertContains(response, f'href="{reverse("vehicles:add")}"')
        self.assertNotContains(response, f'href="{reverse("job_cards:add")}"')

    def test_lists_and_queries_stay_bounded_with_more_records(self):
        with CaptureQueriesContext(connection) as initial:
            self.client.get(self.url)
        JobCard.objects.bulk_create([
            JobCard(workshop=self.workshop, customer=self.customers[0], vehicle=self.vehicles[0], complaint=f'Extra job {index}')
            for index in range(10)
        ])
        InventoryItem.objects.bulk_create([
            InventoryItem(workshop=self.workshop, part_name=f'Extra item {index}', part_number=f'EXTRA-{index}', quantity=0)
            for index in range(10)
        ])
        with CaptureQueriesContext(connection) as expanded:
            response = self.client.get(self.url)
        self.assertEqual(len(initial), len(expanded))
        # Booking counts and today's bounded appointment list add two queries.
        self.assertLessEqual(len(expanded), 12)
        for name in ('recent_jobs', 'recent_customers', 'inventory_alerts'):
            self.assertEqual(len(response.context[name]), 5)

    def test_dashboard_and_legacy_route_reject_post(self):
        for url in (self.url, self.legacy_url):
            self.assertEqual(self.client.post(url).status_code, 405)
