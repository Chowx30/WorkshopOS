from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier

from django.db import connection, connections
from django.test import TransactionTestCase, skipUnlessDBFeature

from accounts.models import User
from billing.models import Invoice
from customers.models import WorkshopCustomer
from inventory.models import InventoryItem
from job_cards.models import JobCard, JobStockMovement
from vehicles.models import Vehicle
from workshops.models import Workshop

from .tools import confirm_tool, execute_tool


@skipUnlessDBFeature('has_select_for_update_no_key')
class PostgreSQLAssistantConfirmationTests(TransactionTestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username='parallel-ai-owner', role=User.Role.WORKSHOP_ADMIN)
        self.workshop = Workshop.objects.create(owner=self.owner, name='Fictional parallel assistant')
        self.customer = WorkshopCustomer.objects.create(workshop=self.workshop, full_name='Parallel customer', phone='0000000000')
        self.car = Vehicle.objects.create(workshop=self.workshop, customer=self.customer, registration_number='PARALLEL-AI',
                                          make='Toyota', model='Corolla')
        self.jobs = [JobCard.objects.create(workshop=self.workshop, customer=self.customer, vehicle=self.car,
                                           complaint=f'Fictional job {i}') for i in range(2)]
        self.item = InventoryItem.objects.create(workshop=self.workshop, part_name='Test part', part_number='TEST-PART',
                                                 quantity=5, billing_unit_price=Decimal('10.00'))

    def approve_concurrently(self, grants):
        ready = Barrier(len(grants))

        def approve(grant):
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET lock_timeout = '5s'")
                owner = User.objects.get(pk=self.owner.pk)
                ready.wait(timeout=5)
                return confirm_tool(owner, grant['id'], grant['operation'], approved=True)['code']
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=len(grants)) as executor:
            return list(executor.map(approve, grants, timeout=15))

    def test_two_confirmed_proposals_cannot_deduct_the_same_stock(self):
        grants = [
            execute_tool(self.owner, 'set_job_parts', {'job_id': job.pk, 'item_id': self.item.pk, 'mode': 'add', 'quantity': 4})['confirmation']
            for job in self.jobs
        ]
        self.assertEqual(self.approve_concurrently(grants).count('ok'), 1)
        self.item.refresh_from_db()
        self.assertEqual((self.item.quantity, JobStockMovement.objects.count()), (1, 1))

    def test_double_click_on_one_approval_creates_one_invoice(self):
        grant = execute_tool(self.owner, 'create_invoice_draft', {'job_id': self.jobs[0].pk})['confirmation']
        self.assertCountEqual(self.approve_concurrently([grant, grant]), ['ok', 'confirmation_used'])
        self.assertEqual(Invoice.objects.filter(job=self.jobs[0]).count(), 1)
