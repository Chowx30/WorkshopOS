from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.db.models.deletion import ProtectedError
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from assistant.inventory_tools import adjust_inventory_stock, apply_adjust_inventory_stock
from assistant.job_tools import apply_update_job_status, update_job_status
from assistant.results import ToolError
from customers.models import WorkshopCustomer
from inventory.models import InventoryItem
from vehicles.models import Vehicle
from workshops.models import Technician, Workshop

from .models import JobCard, JobPartUsage, JobStockMovement, JobTimelineEvent
from .operations import add_customer_progress, set_job_part_quantity


class OperationsFixture(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username='ops-owner', role=User.Role.WORKSHOP_ADMIN)
        cls.other_owner = User.objects.create_user(username='ops-other-owner', role=User.Role.WORKSHOP_ADMIN)
        cls.account = User.objects.create_user(username='ops-customer')
        cls.other_account = User.objects.create_user(username='ops-other-customer')
        cls.workshop = Workshop.objects.create(owner=cls.owner, name='Fictional Workshop')
        cls.other_workshop = Workshop.objects.create(owner=cls.other_owner, name='Other Workshop')
        cls.customer = WorkshopCustomer.objects.create(
            workshop=cls.workshop, account=cls.account, full_name='Casey Fictional', phone='0000000000', notes='private customer notes',
        )
        cls.vehicle = Vehicle.objects.create(workshop=cls.workshop, customer=cls.customer, registration_number='OPS-FIC', make='Toyota', model='Corolla')
        cls.job = JobCard.objects.create(
            workshop=cls.workshop, customer=cls.customer, vehicle=cls.vehicle,
            complaint='Check fictional brakes', diagnosis='private diagnostic text', notes='private job notes',
        )
        cls.technician = Technician.objects.create(
            workshop=cls.workshop, full_name='Alex Wrench', phone='0000000099',
            email='alex-private@example.com', specialization=Technician.Specialization.GENERAL,
        )
        cls.foreign_tech = Technician.objects.create(
            workshop=cls.other_workshop, full_name='Foreign Technician', phone='0000000088',
            specialization=Technician.Specialization.DIAGNOSTICS,
        )
        cls.item = InventoryItem.objects.create(
            workshop=cls.workshop, part_name='Fictional brake pad', part_number='PAD-01',
            quantity=10, unit_price=Decimal('111.11'), billing_unit_price=Decimal('205.25'),
        )
        cls.foreign_item = InventoryItem.objects.create(
            workshop=cls.other_workshop, part_name='Foreign part', part_number='PAD-OTHER',
            quantity=10, billing_unit_price=Decimal('200'),
        )

    def setUp(self):
        self.client.force_login(self.owner)
        self.portal = Client()
        self.portal.force_login(self.account)

    def issue(self, quantity=2, revision=0, **kwargs):
        return set_job_part_quantity(self.owner, self.job.pk, **{
            'quantity': quantity, 'revision': revision, 'token': uuid4(), 'item_id': self.item.pk, **kwargs,
        })

    def set_status(self, status):
        return self.client.post(reverse('job_cards:status', args=[self.job.pk]), {'status': status})


class TechnicianTests(OperationsFixture):
    def test_create_search_edit_deactivate_reactivate_and_workloads(self):
        data = {'full_name': 'Morgan Example', 'phone': '0000000001', 'email': 'morgan@example.com',
                'specialization': Technician.Specialization.HYBRID_EV, 'experience_years': 8}
        create_url = reverse('workshops:technician_add')
        self.assertEqual(self.client.post(create_url, {**data, 'submission_token': uuid4(), 'workshop': self.other_workshop.pk}).status_code, 200)
        self.assertFalse(Technician.objects.filter(full_name=data['full_name']).exists())
        create_payload = {**data, 'submission_token': uuid4()}
        created = self.client.post(create_url, create_payload)
        duplicate = self.client.post(create_url, create_payload)
        self.assertEqual(duplicate.url, created.url)
        self.assertEqual(Technician.objects.filter(full_name=data['full_name']).count(), 1)
        technician = Technician.objects.get(full_name=data['full_name'])
        self.assertEqual(technician.workshop, self.workshop)
        detail_url = reverse('workshops:technician_detail', args=[technician.pk])
        self.assertRedirects(created, detail_url)
        directory = reverse('workshops:technicians')
        self.assertContains(self.client.get(directory, {'q': 'Morgan', 'specialization': 'hybrid_ev'}), 'Morgan Example')
        self.assertNotContains(self.client.get(directory), self.foreign_tech.full_name)
        update = reverse('workshops:technician_edit', args=[technician.pk])
        self.assertRedirects(self.client.post(update, {**data, 'experience_years': 9}), detail_url)
        technician.refresh_from_db()
        self.assertEqual(technician.experience_years, 9)
        form_data = {'complaint': self.job.complaint, 'status': self.job.status, 'technician': technician.pk}
        self.assertEqual(self.client.post(reverse('job_cards:edit', args=[self.job.pk]), form_data).status_code, 302)
        self.assertContains(self.client.get(detail_url), 'Current workload (1)')
        self.assertContains(self.client.get(reverse('job_cards:list'), {'technician': technician.pk}), self.job.reference)
        self.assertContains(self.client.get(reverse('workshops:dashboard')), 'Morgan Example')
        self.set_status(JobCard.Status.COMPLETED)
        self.assertContains(self.client.get(detail_url), 'Completed job history (1)')
        status_url = reverse('workshops:technician_status', args=[technician.pk])
        self.assertEqual(self.client.get(status_url).status_code, 405)
        self.assertRedirects(self.client.post(status_url, {'status': 'inactive'}), detail_url)
        self.job.refresh_from_db()
        technician.refresh_from_db()
        self.assertFalse(technician.is_active)
        self.assertEqual(self.job.technician, technician)
        self.assertContains(self.client.get(directory, {'status': 'inactive'}), 'Morgan Example')
        unrelated_edit = self.client.post(reverse('job_cards:edit', args=[self.job.pk]), {**form_data, 'status': 'completed'})
        self.assertEqual(unrelated_edit.status_code, 302)
        self.assertRedirects(self.client.post(status_url, {'status': 'active'}), detail_url)
        technician.refresh_from_db()
        self.assertTrue(technician.is_active)

    def test_active_primary_technician_scope_enforced_in_forms_and_model(self):
        add_url = reverse('job_cards:add')
        data = {'customer': self.customer.pk, 'vehicle': self.vehicle.pk, 'complaint': 'New fictional job', 'status': 'pending'}
        for tech in (self.foreign_tech, self.technician):
            Technician.objects.filter(pk=tech.pk).update(is_active=tech == self.foreign_tech)
            self.assertIn('technician', self.client.post(add_url, {**data, 'technician': tech.pk}).context['form'].errors)
            with self.assertRaises(ValidationError):
                self.job.technician = tech
                self.job.save(update_fields=['technician'])
        self.job.refresh_from_db()
        self.assertIsNone(self.job.technician_id)
        self.assertEqual(self.client.get(reverse('workshops:technician_detail', args=[self.foreign_tech.pk])).status_code, 404)

    def test_reassignment_records_real_events_and_keeps_history(self):
        second = Technician.objects.create(
            workshop=self.workshop, full_name='Second Technician', phone='0000000002', specialization='other',
        )
        self.job.technician = self.technician
        self.job.save(update_fields=['technician'], actor=self.owner)
        self.job.technician = second
        self.job.save(update_fields=['technician'], actor=self.owner)
        self.job.technician = None
        self.job.save(update_fields=['technician'], actor=self.owner)
        events = list(self.job.timeline_events.exclude(kind='created').values_list('kind', 'technician_id'))
        self.assertEqual(events, [('assigned', self.technician.pk), ('reassigned', second.pk), ('unassigned', second.pk)])
        with self.assertRaises(ProtectedError):
            self.technician.delete()


class JobPartTests(OperationsFixture):
    def test_issue_edit_return_and_replay_use_one_snapshot_and_exact_deltas(self):
        token = uuid4()
        usage, changed = self.issue(3, token=token)
        self.assertTrue(changed)
        self.assertEqual(self.issue(3, token=token), (usage, False))
        self.item.refresh_from_db()
        self.assertEqual(self.item.quantity, 7)
        first_movement = usage.movements.get()
        InventoryItem.objects.filter(pk=self.item.pk).update(part_name='Renamed part', billing_unit_price=Decimal('999.33'))
        with self.assertRaisesMessage(ValidationError, 'Parts usage changed'):
            self.issue(2)
        usage, _ = self.issue(5, first_movement.pk)
        self.assertEqual((usage.part_name, usage.unit_price), ('Fictional brake pad', Decimal('205.25')))
        self.assertEqual(usage.total, Decimal('1026.25'))
        self.item.refresh_from_db()
        self.assertEqual(self.item.quantity, 5)
        usage, _ = self.issue(4, usage.movements.first().pk)
        self.item.refresh_from_db()
        self.assertEqual(self.item.quantity, 6)
        self.issue(0, usage.movements.first().pk)
        self.item.refresh_from_db()
        usage.refresh_from_db()
        self.assertEqual((self.item.quantity, usage.quantity), (10, 0))
        self.assertEqual(JobPartUsage.objects.count(), 1)
        self.assertEqual([row.issued_quantity for row in reversed(list(usage.movements.all()))], [3, 2, -1, -4])
        self.assertContains(self.client.get(reverse('inventory:job_history', args=[self.item.pk])), self.job.reference)

    def test_invalid_requests_foreign_stock_and_insufficient_stock_do_not_write(self):
        for data in ({'quantity': 11}, {'quantity': -1}, {'item_id': self.foreign_item.pk}):
            with self.subTest(data=data), self.assertRaises(ValidationError):
                self.issue(**data)
        self.item.refresh_from_db()
        self.assertEqual(self.item.quantity, 10)
        self.assertEqual(JobStockMovement.objects.count(), 0)
        InventoryItem.objects.filter(pk=self.item.pk).update(billing_unit_price=None)
        with self.assertRaisesMessage(ValidationError, 'Set the customer billing price'):
            self.issue()
        self.assertFalse(JobPartUsage.objects.exists())

    def test_deduction_and_usage_roll_back_if_movement_fails(self):
        with patch.object(JobTimelineEvent.objects, 'create', side_effect=RuntimeError('fictional failure')):
            with self.assertRaises(RuntimeError):
                self.issue()
        self.item.refresh_from_db()
        self.assertEqual(self.item.quantity, 10)
        self.assertFalse(JobPartUsage.objects.exists())
        self.assertFalse(JobStockMovement.objects.exists())

    def test_manual_and_ai_stock_edits_respect_existing_approval_and_keep_billing_price(self):
        url = reverse('inventory:edit', args=[self.item.pk])
        revision = self.client.get(url).context['form'].initial['revision']
        preview = adjust_inventory_stock(self.workshop, {'item_id': self.item.pk, 'direction': 'increase', 'quantity': 5})
        self.issue()
        with self.assertRaises(ToolError) as error:
            apply_adjust_inventory_stock(self.workshop, preview.operation)
        self.assertEqual(error.exception.code, 'stale_confirmation')
        refreshed = adjust_inventory_stock(self.workshop, {'item_id': self.item.pk, 'direction': 'increase', 'quantity': 5})
        apply_adjust_inventory_stock(self.workshop, refreshed.operation)
        # This editor opened at 10. Editing metadata must retain the live quantity of 13.
        response = self.client.post(url, {
            'part_name': 'Adjusted name', 'part_number': self.item.part_number, 'category': '', 'brand': '', 'description': '',
            'quantity': 10, 'revision': revision, 'unit_price': '111.11', 'reorder_level': 1, 'storage_location': '',
        })
        self.assertEqual(response.status_code, 302)
        self.item.refresh_from_db()
        self.assertEqual((self.item.quantity, self.item.billing_unit_price), (13, Decimal('205.25')))

    def test_part_routes_enforce_csrf_scope_post_only_and_forged_fields(self):
        url = reverse('job_cards:parts', args=[self.job.pk])
        data = {'item_id': self.item.pk, 'quantity': 2, 'revision': 0, 'token': uuid4()}
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertEqual(self.portal.post(url, data).status_code, 403)
        self.assertEqual(self.client.post(url, {**data, 'unit_price': '0'}).status_code, 400)
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.owner)
        self.assertEqual(csrf_client.post(url, data).status_code, 403)
        self.assertFalse(JobPartUsage.objects.exists())


class RepairTrackingTests(OperationsFixture):
    def test_customer_view_is_chronological_authorized_and_public_fields_only(self):
        self.job.technician = self.technician
        self.job.estimated_completion = timezone.now()
        self.job.save(update_fields=['technician', 'estimated_completion'], actor=self.owner)
        self.set_status(JobCard.Status.DIAGNOSING)
        self.set_status(JobCard.Status.IN_PROGRESS)
        self.issue()
        token = uuid4()
        self.assertTrue(add_customer_progress(self.owner, self.job.pk, message='Review finished <script>', token=token)[1])
        self.assertFalse(add_customer_progress(self.owner, self.job.pk, message='Review finished <script>', token=token)[1])
        self.set_status(JobCard.Status.COMPLETED)
        url = reverse('customer_portal:repair_detail', args=[self.job.pk])
        response = self.portal.get(url)
        self.assertContains(response, 'Review finished &lt;script&gt;')
        self.assertEqual([event.kind for event in response.context['timeline_page']], [
            'created', 'estimate', 'diagnosing', 'in_progress', 'progress', 'completed',
        ])
        for secret in ('private diagnostic text', 'private job notes', 'private customer notes', self.technician.email, self.technician.phone, self.item.part_name):
            self.assertNotContains(response, secret)
        self.assertContains(self.portal.get(reverse('customer_portal:dashboard')), 'Review finished &lt;script&gt;')
        self.assertEqual(self.client.get(url).status_code, 403)
        self.portal.force_login(self.other_account)
        self.assertEqual(self.portal.get(url).status_code, 404)
        self.portal.force_login(self.account)
        JobCard.objects.filter(pk=self.job.pk).update(workshop=self.other_workshop)
        self.assertEqual(self.portal.get(url).status_code, 404)

    def test_ai_status_and_reopen_append_events_without_duplicate_transitions(self):
        preview = update_job_status(self.workshop, {'job_id': self.job.pk, 'status': 'completed'})
        apply_update_job_status(self.workshop, preview.operation)
        self.set_status('completed')
        self.set_status('pending')
        self.assertEqual(list(self.job.timeline_events.values_list('kind', flat=True)), ['created', 'completed', 'reopened'])
        self.assertEqual(self.job.timeline_events.get(kind='completed').actor, self.owner)

    def test_legacy_job_has_no_fabricated_timeline(self):
        job, = JobCard.objects.bulk_create([
            JobCard(workshop=self.workshop, customer=self.customer, vehicle=self.vehicle, complaint='Legacy complaint', status='diagnosing'),
        ])
        response = self.portal.get(reverse('customer_portal:repair_detail', args=[job.pk]))
        self.assertContains(response, 'No timeline events have been recorded.')
        self.assertFalse(job.timeline_events.exists())
