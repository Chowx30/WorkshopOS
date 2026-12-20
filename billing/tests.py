from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.db.models.deletion import ProtectedError
from django.test import Client
from django.urls import reverse

from job_cards.models import JobCard, JobTimelineEvent
from job_cards.test_operations import OperationsFixture

from .models import Invoice, InvoiceLine, Payment
from .queries import finance_summary, workshop_invoices
from .services import create_invoice, invoice_preview, issue_invoice, record_payment, save_invoice_draft


class InvoiceTests(OperationsFixture):
    def charge(self, **changes):
        return {'kind': 'labour', 'description': 'Brake labour', 'quantity': 1, 'unit_price': Decimal('100.25'), **changes}

    def draft(self, charges=None, discount=Decimal('0'), parts=True):
        if parts:
            self.issue()
        invoice, _ = create_invoice(self.owner, self.job.pk)
        return save_invoice_draft(
            self.owner, self.job.pk, revision=invoice_preview(invoice)['revision'],
            charges=charges if charges is not None else [self.charge()], discount=discount,
        )

    def issue_bill(self, **kwargs):
        draft = self.draft(**kwargs)
        return issue_invoice(self.owner, self.job.pk, revision=invoice_preview(draft)['revision'])[0]

    def pay(self, amount, token=None, **extra):
        return record_payment(
            self.owner, self.job.pk, token=token or uuid4(), amount=Decimal(amount),
            method=extra.get('method', 'cash'), transaction_reference=extra.get('reference', ''),
        )

    def test_preview_issue_prices_snapshots_and_immutable_parts(self):
        invoice = self.draft(discount=Decimal('10.15'))
        preview = invoice_preview(invoice)
        self.assertEqual((preview['subtotal'], preview['total']), (Decimal('510.75'), Decimal('500.60')))
        self.assertEqual(preview['lines'][-1].unit_price, Decimal('205.25'))
        self.assertEqual(invoice.lines.count(), 1)
        self.assertEqual(create_invoice(self.owner, self.job.pk), (invoice, False))
        issued, changed = issue_invoice(self.owner, self.job.pk, revision=preview['revision'])
        self.assertTrue(changed)
        self.assertEqual(issue_invoice(self.owner, self.job.pk, revision=preview['revision']), (issued, False))
        self.assertEqual(Invoice.objects.count(), 1)
        self.assertEqual(issued.lines.count(), 2)
        self.assertEqual(issued.lines.get(kind='part').part_number, self.item.part_number)
        self.assertEqual(issued.job_reference, self.job.reference)
        self.item.refresh_from_db()
        self.assertEqual(self.item.quantity, 8)
        with self.assertRaisesMessage(ValidationError, 'parts are locked'):
            self.issue(1, self.job.part_usages.get().movements.first().pk)
        with self.assertRaisesMessage(ValidationError, 'Issued invoices cannot be edited'):
            save_invoice_draft(self.owner, self.job.pk, charges=[], discount=Decimal('0'), revision=preview['revision'])
        self.customer.full_name = 'Changed customer name'
        self.customer.save(update_fields=['full_name'])
        self.assertEqual(invoice_preview(issued)['customer_details']['full_name'], 'Casey Fictional')
        self.assertEqual(issued.payment_status, Invoice.PaymentStatus.UNPAID)
        self.job.refresh_from_db()
        self.assertEqual(self.job.status, JobCard.Status.PENDING)
        self.assertEqual(self.job.timeline_events.filter(kind=JobTimelineEvent.Kind.INVOICE).count(), 1)
        with self.assertRaises(ProtectedError):
            self.job.delete()
        with self.assertRaises(ProtectedError):
            issued.delete()

    def test_invalid_discounts_and_lines_roll_back_and_stale_preview_cannot_issue(self):
        draft = self.draft(parts=False)
        revision = invoice_preview(draft)['revision']
        for discount in ('-0.01', '100.26', '0.001'):
            with self.subTest(discount=discount), self.assertRaises(ValidationError):
                save_invoice_draft(self.owner, self.job.pk, charges=[self.charge()], discount=Decimal(discount), revision=revision)
        for invalid in (self.charge(unit_price=Decimal('-0.01')), self.charge(quantity=0), self.charge(kind='part')):
            with self.assertRaises(ValidationError):
                save_invoice_draft(self.owner, self.job.pk, charges=[invalid], discount=Decimal('0'), revision=revision)
        draft.refresh_from_db()
        self.assertEqual(draft.lines.get().description, 'Brake labour')
        self.assertEqual(draft.discount, Decimal('0'))
        self.issue()
        with self.assertRaisesMessage(ValidationError, 'preview changed'):
            issue_invoice(self.owner, self.job.pk, revision=revision)
        self.assertEqual(InvoiceLine.objects.count(), 1)

    def test_payment_history_idempotency_and_exact_balance(self):
        invoice = self.issue_bill(charges=[self.charge(unit_price=Decimal('0.30'))], parts=False)
        token = uuid4()
        first, created = self.pay('0.10', token, method='bkash', reference='FIC-REF')
        self.assertTrue(created)
        self.assertEqual(self.pay('0.10', token, method='bkash', reference='FIC-REF'), (first, False))
        with self.assertRaisesMessage(ValidationError, 'already been used'):
            self.pay('0.11', token)
        with self.assertRaisesMessage(ValidationError, 'this method and transaction reference'):
            self.pay('0.01', method='bkash', reference='FIC-REF')
        for amount in ('-0.01', '0', '0.21', '0.001'):
            with self.assertRaises(ValidationError):
                self.pay(amount)
        self.assertEqual(invoice.payment_status, Invoice.PaymentStatus.PARTIAL)
        self.assertEqual(invoice.outstanding, Decimal('0.20'))
        self.assertContains(self.portal.get(reverse('customer_portal:dashboard')), 'BDT 0.20 due')
        second, _ = self.pay('0.20', method='card')
        self.assertEqual((first.recorded_by, second.recorded_by), (self.owner, self.owner))
        self.assertEqual(list(invoice.payments.values_list('amount', flat=True)), [Decimal('0.20'), Decimal('0.10')])
        self.assertEqual((invoice.outstanding, invoice.payment_status), (Decimal('0'), Invoice.PaymentStatus.PAID))
        self.assertEqual(self.job.timeline_events.filter(kind=JobTimelineEvent.Kind.PAYMENT).count(), 2)
        self.assertEqual(finance_summary(workshop_invoices(self.workshop)), {
            'invoiced': Decimal('0.30'), 'collected': Decimal('0.30'), 'outstanding': Decimal('0'), 'unpaid': 0,
        })
        self.assertContains(self.client.get(reverse('billing:list'), {'status': 'paid'}), invoice.reference)
        self.assertNotContains(self.client.get(reverse('billing:list'), {'status': 'partial'}), invoice.reference)

    def test_fully_discounted_invoice_has_no_balance_or_cash_receipt(self):
        invoice = self.issue_bill(parts=False, discount=Decimal('100.25'))
        self.assertEqual((invoice.grand_total, invoice.outstanding, invoice.payment_status),
                         (Decimal('0'), Decimal('0'), Invoice.PaymentStatus.PAID))
        self.assertFalse(invoice.payments.exists())
        with self.assertRaises(ValidationError):
            self.pay('0.01')
        self.assertContains(self.client.get(reverse('billing:list'), {'status': 'paid'}), invoice.reference)
        self.assertEqual(finance_summary(workshop_invoices(self.workshop))['collected'], Decimal('0'))

    def test_draft_payment_is_rejected_and_failed_append_rolls_back(self):
        draft = self.draft(parts=False)
        with self.assertRaisesMessage(ValidationError, 'Issue the invoice'):
            self.pay('1.00')
        issue_invoice(self.owner, self.job.pk, revision=invoice_preview(draft)['revision'])
        with patch.object(JobTimelineEvent.objects, 'create', side_effect=RuntimeError('fictional failure')):
            with self.assertRaises(RuntimeError):
                self.pay('1.00')
        self.assertFalse(Payment.objects.exists())

    def test_routes_are_scoped_and_customer_never_sees_internal_cost_or_draft(self):
        invoice = self.draft()
        detail_url = reverse('billing:detail', args=[invoice.pk])
        detail = reverse('customer_portal:invoice_detail', args=[invoice.pk])
        print_url = reverse('customer_portal:invoice_print', args=[invoice.pk])
        self.assertEqual(self.client.get(reverse('billing:print', args=[invoice.pk])).status_code, 404)
        self.assertEqual(self.portal.get(detail).status_code, 404)
        self.assertEqual(self.portal.get(print_url).status_code, 404)
        self.assertNotContains(self.portal.get(reverse('customer_portal:invoices')), invoice.reference)
        revision = self.client.get(detail_url).context['issue_form'].initial['revision']
        issue_url = reverse('billing:issue', args=[invoice.pk])
        self.assertEqual(self.client.get(issue_url).status_code, 405)
        self.assertEqual(self.client.post(issue_url, {'revision': revision, 'grand_total': 0}).status_code, 400)
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.owner)
        self.assertEqual(browser.post(issue_url, {'revision': revision}).status_code, 403)
        response = self.client.post(issue_url, {'revision': revision})
        self.assertRedirects(response, detail_url)
        self.pay('1.00', method='nagad', reference='PRIVATE-TRANSFER')
        for url in (detail, print_url):
            response = self.portal.get(url)
            self.assertContains(response, 'Fictional brake pad')
            self.assertContains(response, '205.25')
            self.assertNotContains(response, '111.11')
            self.assertNotContains(response, 'PRIVATE-TRANSFER')
            self.assertNotContains(response, self.owner.username)
        self.assertContains(self.client.get(detail_url), 'PRIVATE-TRANSFER')
        self.assertContains(self.client.get(reverse('billing:list'), {'q': 'Casey'}), invoice.reference)
        self.portal.force_login(self.other_account)
        for url in (detail, print_url):
            self.assertEqual(self.portal.get(url).status_code, 404)
        self.client.force_login(self.other_owner)
        self.assertEqual(self.client.get(detail_url).status_code, 404)
        self.assertEqual(self.client.post(reverse('billing:payment', args=[invoice.pk])).status_code, 404)
        self.assertNotContains(self.client.get(reverse('billing:list')), invoice.reference)
        self.assertEqual(finance_summary(workshop_invoices(self.other_workshop))['outstanding'], Decimal('0'))

    def test_web_edit_rejects_forged_total_and_accepts_reviewed_charge(self):
        invoice, _ = create_invoice(self.owner, self.job.pk)
        url = reverse('billing:edit', args=[invoice.pk])
        response = self.client.get(url)
        self.assertContains(response, 'Customer billing price', count=0)
        data = {'revision': response.context['form'].initial['revision'], 'discount': '1.50',
                'form-TOTAL_FORMS': '1', 'form-INITIAL_FORMS': '0', 'form-MIN_NUM_FORMS': '0', 'form-MAX_NUM_FORMS': '30',
                'form-0-description': 'Approved inspection', 'form-0-kind': 'service', 'form-0-unit_price': '40.50', 'form-0-quantity': 2}
        self.assertEqual(self.client.post(url, {**data, 'grand_total': '0.00'}).status_code, 400)
        self.assertFalse(invoice.lines.exists())
        self.assertRedirects(self.client.post(url, data), reverse('billing:detail', args=[invoice.pk]))
        invoice.refresh_from_db()
        self.assertEqual(invoice_preview(invoice)['total'], Decimal('79.50'))
