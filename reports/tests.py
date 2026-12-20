from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from django.test import Client
from django.urls import reverse

from billing.models import Invoice, Payment
from billing.services import create_invoice, invoice_preview, issue_invoice, record_payment, save_invoice_draft
from job_cards.models import JobCard
from job_cards.operations import set_job_part_quantity
from quotations.tests import QuotationFixture
from workshops.models import Technician

from . import queries


class ReportsTests(QuotationFixture):
    def bill(self, *, amount='400.00', discount='0.00'):
        invoice, _ = create_invoice(self.owner, self.job.pk)
        invoice = save_invoice_draft(self.owner, self.job.pk, discount=Decimal(discount), revision=invoice_preview(invoice)['revision'],
                                     charges=[{'kind': 'labour', 'description': 'Confirmed service', 'unit_price': Decimal(amount), 'quantity': 1}])
        return issue_invoice(self.owner, self.job.pk, revision=invoice_preview(invoice)['revision'])[0]

    def test_finance_uses_issue_and_payment_dates_without_double_counting(self):
        invoice = self.bill(discount='50.00')
        for amount in ('50.00', '75.00'):
            record_payment(self.owner, self.job.pk, amount=Decimal(amount), method='cash', transaction_reference='', token=uuid4())
        Invoice.objects.filter(pk=invoice.pk).update(issued_at=datetime(2026, 12, 1, 17, 59, tzinfo=UTC))
        first, second = list(Payment.objects.order_by('pk'))
        Payment.objects.filter(pk=first.pk).update(created_at=datetime(2026, 12, 1, 18, 0, tzinfo=UTC))
        Payment.objects.filter(pk=second.pk).update(created_at=datetime(2026, 12, 2, 18, 0, tzinfo=UTC))
        dec1 = queries.Period(date(2026, 12, 1), date(2026, 12, 1))
        dec2 = queries.Period(date(2026, 12, 2), date(2026, 12, 2))
        self.assertEqual(queries.collected_total(self.workshop, dec2), Decimal('50'))
        self.assertEqual(queries.collections_by_period(self.workshop, dec2), [(date(2026, 12, 2), Decimal('50'))])
        totals = dict(queries.finance(self.workshop, dec1)[0]['rows'])
        self.assertEqual((totals['Invoiced (BDT)'], totals['Issued invoices'], totals['Partially paid']), (Decimal('350'), 1, 1))
        self.assertEqual(queries.invoice_balances(self.workshop), [['Fictional Customer', Decimal('225')]])
        self.assertEqual(queries.invoice_balances(self.other_workshop), [])
        self.assertEqual(queries.business_period('previous_month', today=date(2026, 1, 5)).start, date(2025, 12, 1))

    def test_jobs_parts_technicians_and_quote_revision_reports(self):
        today = queries.business_period('today')
        technician = Technician.objects.create(workshop=self.workshop, full_name='Fictional Tech', phone='0000000000', specialization='engine')
        self.job.technician = technician
        self.job.save(update_fields=['technician'])
        self.assertEqual(queries.technician_rows(self.workshop, today)[0]['active'], 1)
        usage, _ = set_job_part_quantity(self.owner, self.job.pk, item_id=self.item.pk, quantity=3, revision=0, token=uuid4())
        set_job_part_quantity(self.owner, self.job.pk, item_id=self.item.pk, quantity=2,
                              revision=usage.movements.first().pk, token=uuid4())
        self.assertEqual(queries.parts_rows(self.workshop, today), [
            {'name': self.item.part_name, 'number': self.item.part_number, 'issued': 3, 'returned': 1, 'net': 2},
        ])
        first = self.decide(self.send(self.draft(qty=3)), decision='rejected')
        second = self.decide(self.send(self.draft(first, qty=3)))
        self.job.status = JobCard.Status.COMPLETED
        self.job.save(update_fields=['status'])
        self.assertEqual(queries.technician_rows(self.workshop, today)[0]['completed'], 1)
        self.assertEqual(dict(queries.jobs(self.workshop, today)[0]['rows'])['Completed in period'], 1)
        counts = dict(queries.quotations(self.workshop, today)[0]['rows'])
        self.assertEqual((counts['Issued quotations'], counts['Approved quotations'], counts['Rejected quotations']), (1, 1, 0))
        self.assertEqual(second.total, counts['Approved quotation value (BDT)'])
        self.assertEqual(dict(queries.inventory(self.workshop, today)[0]['rows'])['Total stock quantity'], 8)

    def test_returning_customer_needs_a_new_job_after_a_previous_visit(self):
        earlier = datetime(2024, 2, 28, 14, tzinfo=UTC)
        in_period = datetime(2024, 2, 28, 18, tzinfo=UTC)
        leap_day = queries.business_period('today', today=date(2024, 2, 29))
        JobCard.objects.filter(pk=self.job.pk).update(created_at=earlier, completed_at=in_period, status=JobCard.Status.COMPLETED)
        metrics = dict(queries.customers(self.workshop, leap_day)[0]['rows'])
        self.assertEqual(metrics['Returning customers with new Job Cards'], 0)
        self.assertEqual(metrics['Customers with completed services in period'], 1)
        JobCard.objects.create(workshop=self.workshop, customer=self.workshop_customer, vehicle=self.vehicle,
                               created_at=in_period, complaint='Fictional return visit')
        self.assertEqual(dict(queries.customers(self.workshop, leap_day)[0]['rows'])['Returning customers with new Job Cards'], 1)
        self.assertEqual(dict(queries.overview(self.workshop, leap_day))['Active customers in period'], 1)

    def test_presets_cross_month_and_year_boundaries(self):
        jan_1 = date(2025, 1, 1)
        expected = {
            'today': (jan_1, jan_1), 'yesterday': (date(2024, 12, 31), date(2024, 12, 31)),
            'last7': (date(2024, 12, 26), jan_1), 'last30': (date(2024, 12, 3), jan_1),
            'month': (jan_1, date(2025, 1, 31)), 'previous_month': (date(2024, 12, 1), date(2024, 12, 31)),
        }
        for name, (start, end) in expected.items():
            with self.subTest(preset=name):
                self.assertEqual(queries.business_period(name, today=jan_1), queries.Period(start, end))
        self.assertEqual(queries.business_period('previous_month', today=date(2024, 3, 1)).end, date(2024, 2, 29))

    def test_overview_labels_recent_chart_when_a_long_period_is_selected(self):
        days = [(date(2024, 1, 1) + timedelta(days=i), Decimal(i + 1)) for i in range(31)]
        self.client.force_login(self.owner)
        with patch('reports.views.collections_by_period', return_value=days):
            response = self.client.get(reverse('reports:overview'), {'period': 'custom', 'start': '2024-01-01', 'end': '2024-01-31'})
        self.assertEqual(response.context['chart'], days[1:])
        self.assertContains(response, '30 most recent dates with collections')

    def test_report_pages_exports_and_csv_safety(self):
        self.workshop_customer.full_name = '=Fictional Formula'
        self.workshop_customer.save(update_fields=['full_name'])
        self.bill()
        owner = Client()
        owner.force_login(self.owner)
        for category in queries.CATEGORIES:
            response = owner.get(reverse('reports:category', args=[category]))
            self.assertEqual(response.status_code, 200, category)
        printable = owner.get(reverse('reports:print', args=['finance']), {'period': 'month'})
        self.assertContains(printable, 'Print / Save as PDF')
        export = owner.get(reverse('reports:csv', args=['finance']), {'period': 'today'})
        self.assertEqual(export['Content-Type'], 'text/csv; charset=utf-8')
        self.assertIn("'=Fictional Formula", export.content.decode())
        self.assertEqual(owner.get(reverse('reports:overview'), {'period': 'custom'}).status_code, 400)
        for start, end in (('0001-01-01', '2026-01-01'), ('2026-01-01', '9999-12-31')):
            response = owner.get(reverse('reports:overview'), {'period': 'custom', 'start': start, 'end': end})
            self.assertEqual(response.status_code, 400)
        owner.force_login(self.outsider)
        self.assertNotContains(owner.get(reverse('reports:csv', args=['finance'])), 'Fictional Formula')
        owner.force_login(self.customer)
        self.assertEqual(owner.get(reverse('reports:overview')).status_code, 403)
        self.assertEqual(owner.get(reverse('reports:csv', args=['finance'])).status_code, 403)
