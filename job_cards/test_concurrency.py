from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.db import connection, connections
from django.test import TransactionTestCase, skipUnlessDBFeature

from accounts.models import User
from billing.models import Invoice
from billing.services import create_invoice, invoice_preview, issue_invoice, record_payment
from customers.models import WorkshopCustomer
from inventory.models import InventoryItem
from notifications.models import Notification
from quotations.services import create_quote, decide_quote, preview_quote, save_draft, send_quote
from vehicles.models import Vehicle
from workshops.models import Workshop

from .models import JobCard, JobStockMovement
from .operations import set_job_part_quantity


@skipUnlessDBFeature('has_select_for_no_key_update')
class PostgreSQLOperationConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username='parallel-owner', role=User.Role.WORKSHOP_ADMIN)
        self.workshop = Workshop.objects.create(owner=self.owner, name='Parallel Test Workshop')
        customer = WorkshopCustomer.objects.create(workshop=self.workshop, full_name='Test Person', phone='0000000000')
        vehicle = Vehicle.objects.create(workshop=self.workshop, customer=customer, registration_number='PARALLEL', make='Honda', model='Fit')
        self.jobs = [JobCard.objects.create(workshop=self.workshop, customer=customer, vehicle=vehicle, complaint=f'Fictional job {i}') for i in range(2)]
        self.item = InventoryItem.objects.create(
            workshop=self.workshop, part_name='Parallel Test Part', part_number='PART', quantity=5, billing_unit_price=Decimal('25.00'),
        )

    def concurrently(self, *actions):
        barrier = Barrier(len(actions))

        def run(action):
            try:
                # Threads use separate connections against the disposable test database.
                with connection.cursor() as cursor:
                    cursor.execute("SET lock_timeout = '5s'")
                owner = User.objects.get(pk=self.owner.pk)
                barrier.wait(timeout=5)
                return action(owner)[1]
            except ValidationError:
                return False
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=len(actions)) as executor:
            return list(executor.map(run, actions, timeout=15))

    def issue(self, owner, job, quantity, token=None):
        return set_job_part_quantity(owner, job.pk, item_id=self.item.pk, quantity=quantity, revision=0, token=token or uuid4())

    def test_two_jobs_competing_for_the_same_stock_allow_only_one_issue(self):
        results = self.concurrently(
            lambda owner: self.issue(owner, self.jobs[0], 4),
            lambda owner: self.issue(owner, self.jobs[1], 4),
        )
        self.item.refresh_from_db()
        self.assertEqual(sorted(results), [False, True])
        self.assertEqual((self.item.quantity, JobStockMovement.objects.count()), (1, 1))

    def test_parallel_retries_on_one_job_deduct_only_once(self):
        token = uuid4()
        actions = [lambda owner: self.issue(owner, self.jobs[0], 2, token)] * 2
        self.assertEqual(sorted(self.concurrently(*actions)), [False, True])
        self.item.refresh_from_db()
        self.assertEqual((self.item.quantity, JobStockMovement.objects.count()), (3, 1))

    def test_parallel_payments_cannot_overpay(self):
        job = self.jobs[0]
        self.issue(self.owner, job, 2)
        invoice, _ = create_invoice(self.owner, job.pk)
        issue_invoice(self.owner, job.pk, revision=invoice_preview(invoice)['revision'])

        def payment(owner):
            return record_payment(owner, job.pk, amount=Decimal('30'), method='cash', transaction_reference='', token=uuid4())

        self.assertEqual(sorted(self.concurrently(payment, payment)), [False, True])
        invoice.refresh_from_db()
        self.assertEqual(invoice.amount_paid, Decimal('30.00'))

    def test_parallel_invoice_creation_uses_one_invoice(self):
        job = self.jobs[0]
        create = lambda owner: create_invoice(owner, job.pk)
        self.assertEqual(sorted(self.concurrently(create, create)), [False, True])
        self.assertEqual(Invoice.objects.filter(job=job).count(), 1)

    def test_parallel_customer_approvals_record_one_decision(self):
        job = self.jobs[0]
        customer = User.objects.create_user(username='parallel-portal-customer')
        job.customer.account = customer
        job.customer.save(update_fields=['account'])
        quote, _ = create_quote(self.owner, job.pk)
        quote = save_draft(
            self.owner, job.pk, quote.pk, token=preview_quote(quote)['revision_token'],
            charges=[{'kind': 'labour', 'description': 'Brake inspection', 'quantity': 1, 'unit_price': Decimal('25.00')}],
            discount=Decimal('0'), validity_days=14, remarks='', terms='',
        )
        quote = send_quote(self.owner, job.pk, quote.pk, token=preview_quote(quote)['revision_token'])
        token = preview_quote(quote)['revision_token']

        def approve(_owner):
            decide_quote(User.objects.get(pk=customer.pk), job.pk, quote.pk, token=token, decision='approved', source='portal')
            return None, True

        self.assertEqual(sorted(self.concurrently(approve, approve)), [False, True])
        quote.refresh_from_db()
        self.assertEqual((quote.status, quote.decided_by_id), ('approved', customer.pk))
        self.assertEqual(Notification.objects.filter(event_key=f'quotation:{quote.pk}:approved').count(), 1)
