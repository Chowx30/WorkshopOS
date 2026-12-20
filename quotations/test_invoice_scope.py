from decimal import Decimal

from django.urls import reverse

from assistant.tools import confirm_tool, execute_tool
from billing.models import InvoiceLine
from billing.services import invoice_preview, save_invoice_draft
from inventory.models import InventoryItem
from job_cards.models import JobPartUsage

from .services import compare_invoice_quote, create_quote, save_draft
from .tests import QuotationFixture


def charge(description, quantity=1, price='0', kind='service'):
    return {'kind': kind, 'description': description, 'quantity': quantity, 'unit_price': Decimal(price)}


class InvoiceScopeTests(QuotationFixture):
    def approve_quote(self, lines, *, discount='10', previous=None):
        quote, _ = create_quote(self.owner, self.job.pk, previous_id=previous.pk if previous else None,
                                token=self.token(previous) if previous else None)
        quote = save_draft(self.owner, self.job.pk, quote.pk, charges=lines, token=self.token(quote),
                           discount=Decimal(discount), validity_days=14, remarks='', terms='')
        return self.decide(self.send(quote))

    def test_compares_scope_independently_from_invoice_amount(self):
        labour = charge('Workshop labour', price='100', kind='labour')
        free = charge('Free inspection', 3)
        approved = self.approve_quote([labour, free, charge('WASH', price='30'), charge('  wash  ', price='30')])
        normal = charge('Wash', 2, '30')
        cases = (
            ('unchanged invoice and normalized repeated lines', [labour, free, normal], '10', False),
            ('additional free service', [labour, free, normal, charge('Inspection follow-up')], '10', True),
            ('extra free unit', [labour, charge('free    INSPECTION', 4), normal], '10', True),
            ('fewer free units', [labour, charge('FREE INSPECTION', 2), normal], '10', False),
            ('removed free service', [labour, normal], '10', False),
            ('paid service offset by a discount', [labour, free, normal, charge('New service', price='25')], '35', True),
            ('increased unit price offset by a discount', [labour, free, charge('Wash', 2, '35')], '20', True),
            ('increased quantity at a reduced unit price', [labour, free, charge('Wash', 3, '20')], '10', True),
            ('additional discount', [labour, free, normal], '35', False),
            ('reduced discount', [labour, free, normal], '5', True),
            ('full discount', [labour, free, normal], '160', False),
        )
        for label, charges, discount, needs_approval in cases:
            with self.subTest(label=label):
                lines = [InvoiceLine(**line) for line in charges]
                total = sum(line.total for line in lines) - Decimal(discount)
                _, problems = compare_invoice_quote(approved, lines, total)
                self.assertEqual(bool(problems), needs_approval)

    def test_parts_match_item_identity_and_combine_repeated_estimates(self):
        second_part = InventoryItem.objects.create(workshop=self.workshop, part_name=self.item.part_name,
                                                   part_number='PAD-OTHER', quantity=10, billing_unit_price=Decimal('0'))
        quote = self.approve_quote([{'kind': 'part', 'item_id': self.item.pk, 'quantity': qty, 'unit_price': Decimal('0')}
                                    for qty in (1, 2)], discount='0')
        matched = InvoiceLine(**charge(self.item.part_name, 3, kind='part'), usage=JobPartUsage(item=self.item))
        self.assertEqual(compare_invoice_quote(quote, [matched], Decimal('0')), ([], []))
        same_name = InvoiceLine(**charge(second_part.part_name, 3, kind='part'), usage=JobPartUsage(item=second_part))
        _, problems = compare_invoice_quote(quote, [same_name], Decimal('0'))
        self.assertTrue(problems)
        matched.quantity = 4
        _, problems = compare_invoice_quote(quote, [matched], Decimal('0'))
        self.assertTrue(problems)

    def test_higher_price_cannot_be_applied_to_additional_units_by_offsetting_other_lines(self):
        quote = self.approve_quote([charge('Inspection', 1, '100'), charge('inspection', 2, '50')], discount='0')
        redistributed = [InvoiceLine(**charge('Inspection', 2, '100')), InvoiceLine(**charge('inspection'))]
        _, problems = compare_invoice_quote(quote, redistributed, Decimal('200'))
        self.assertTrue(problems)
        reduced = [InvoiceLine(**charge('Inspection', 2, '50')), InvoiceLine(**charge('Inspection', 1, '80'))]
        self.assertFalse(compare_invoice_quote(quote, reduced, Decimal('180'))[1])

    def test_web_and_ai_issue_only_after_approval_of_free_scope(self):
        labour = charge('Workshop labour', price='87.25', kind='labour')
        free = charge('Free inspection')
        approved = self.approve_quote([labour], discount='0')
        invoice, _ = self.convert(approved)
        invoice = save_invoice_draft(self.owner, self.job.pk, charges=[labour, free], discount=Decimal('0'),
                                     revision=invoice_preview(invoice)['revision'])
        self.client.force_login(self.owner)
        url = reverse('billing:issue', args=[invoice.pk])
        manual = self.client.post(url, {'revision': invoice_preview(invoice)['revision']})
        self.assertContains(manual, 'revised quotation for approval', status_code=400)
        result = execute_tool(self.owner, 'issue_invoice', {'invoice_id': invoice.pk})
        self.assertEqual(result['code'], 'invalid_input')
        self.assertIn('revised quotation for approval', result['message'])
        invoice.refresh_from_db()
        self.assertFalse(invoice.is_issued)

        revised = self.approve_quote([labour, free], discount='0', previous=approved)
        stale = self.client.post(url, {'revision': invoice_preview(invoice)['revision']})
        self.assertContains(stale, 'latest approved quotation first', status_code=400)
        invoice, _ = self.convert(revised, invoice)
        proposal = execute_tool(self.owner, 'issue_invoice', {'invoice_id': invoice.pk})
        self.assertEqual(proposal['code'], 'confirmation_required')
        self.assertFalse(type(invoice).objects.get(pk=invoice.pk).is_issued)
        grant = proposal['confirmation']
        result = confirm_tool(self.owner, grant['id'], grant['operation'], approved=True)
        self.assertEqual(result['code'], 'ok')
        invoice.refresh_from_db()
        self.assertEqual((invoice.grand_total, invoice.quotation_id), (Decimal('87.25'), revised.pk))
        self.assertEqual(invoice.lines.count(), 2)
        self.assertEqual(self.client.post(url, {'revision': invoice_preview(invoice)['revision']}).status_code, 302)
        self.assertEqual(invoice.lines.count(), 2)
