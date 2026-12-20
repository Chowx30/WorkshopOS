from datetime import timedelta
from decimal import Decimal
from typing import NamedTuple
from uuid import uuid4

from django.contrib.auth.models import AnonymousUser
from django.utils import timezone

from billing.models import Invoice
from billing.services import create_invoice, invoice_preview, issue_invoice, record_payment, save_invoice_draft
from job_cards.models import JobCard
from job_cards.operations import set_job_part_quantity
from notifications.models import Notification
from quotations.models import Quotation
from quotations.services import decide_quote, preview_quote

from .gemini_tools import declarations, provider_result
from .models import ToolConfirmation
from .test_operational_tools import OperationalAssistantFixture
from .tools import TOOLS, cancel_tool, confirm_tool, execute_tool


class Call(NamedTuple):
    name: str
    arguments: dict


class RegistryContractTests(OperationalAssistantFixture):
    def setUp(self):
        super().setUp()
        self.checked = set()

    def verify_tool(self, name, **arguments):
        with self.subTest(tool=name):
            self.checked.add(name)
            tool = TOOLS[name]
            for user in (AnonymousUser(), self.customer):
                self.assertEqual(execute_tool(user, name, arguments)['code'], 'forbidden')
            self.assertEqual(execute_tool(self.owner, name, arguments, workshop_id=self.other_workshop.pk)['code'], 'forbidden')
            self.assertEqual(execute_tool(self.owner, name, {**arguments, 'unsupported_audit_field': True})['code'], 'invalid_input')
            for required in tool.parameters['required']:
                missing = dict(arguments)
                del missing[required]
                self.assertIn(execute_tool(self.owner, name, missing)['code'], {'missing_fields', 'invalid_input'})

            result = self.tool(name, arguments)
            self.assertEqual(result['action'], name)
            self.assertTrue(result['message'])
            self.assertNotIn('Fictional-private-body', str(provider_result(result)))
            if tool.apply is None:
                self.assertEqual(result['code'], 'ok', result)
                return result['data']

            self.assertEqual(result['code'], 'confirmation_required', result)
            self.assertTrue(result['data']['preview'])
            self.assertNotIn('confirmation', provider_result(result))
            grant = result['confirmation']
            grant_args = grant['id'], grant['operation']
            self.assertEqual(confirm_tool(self.owner, *grant_args)['code'], 'approval_required')
            self.assertEqual(confirm_tool(self.outsider, *grant_args, approved=True)['code'], 'invalid_confirmation')
            self.assertEqual(confirm_tool(self.owner, grant['id'], {**grant['operation'], 'changed': True}, approved=True)['code'],
                             'confirmation_mismatch')

            expired = self.tool(name, arguments)['confirmation']
            ToolConfirmation.objects.filter(pk=expired['id']).update(expires_at=timezone.now() - timedelta(seconds=1))
            self.assertEqual(confirm_tool(self.owner, expired['id'], expired['operation'], approved=True)['code'], 'confirmation_expired')
            canceled = self.tool(name, arguments)['confirmation']
            canceled_args = canceled['id'], canceled['operation']
            self.assertEqual(cancel_tool(self.owner, *canceled_args)['code'], 'canceled')
            self.assertEqual(confirm_tool(self.owner, *canceled_args, approved=True)['code'], 'confirmation_used')

            committed = confirm_tool(self.owner, *grant_args, approved=True)
            self.assertEqual(committed['code'], 'ok', committed)
            self.assertNotIn('Fictional-private-body', str(provider_result(committed)))
            self.assertEqual(confirm_tool(self.owner, *grant_args, approved=True)['code'], 'confirmation_used')
            return committed['data']

    def verify_many(self, *calls):
        for name, arguments in calls:
            self.verify_tool(name, **arguments)

    def test_registry_contract_and_confirmed_operation_for_all_tools(self):
        schemas = {declaration.name: declaration.model_dump_json() for declaration in declarations()}
        self.assertEqual(set(schemas), set(TOOLS))
        self.assertEqual(sum(tool.apply is not None for tool in TOOLS.values()), 35)

        job = self.job()
        job_args = {'job_id': job.pk}
        customer = {'customer_id': job.customer_id}
        vehicle = {'vehicle_id': job.vehicle_id}
        item = {'item_id': self.item.pk}
        technician = {'technician_id': self.tech.pk}

        self.verify_many(
            Call('search_customers', {'query': job.customer.full_name}), Call('get_customer_details', customer),
            Call('count_customers', {}), Call('create_customer', {'full_name': 'Another Fictional Customer', 'phone': '0000001000'}),
            Call('update_customer', {**customer, 'changes': {'notes': 'Fictional-private-body'}}),
            Call('search_vehicles', vehicle), Call('get_vehicle_details', vehicle), Call('count_vehicles', {}),
            Call('get_vehicle_active_repairs', vehicle), Call('get_vehicle_service_history', vehicle),
            Call('register_vehicle', {**customer, 'registration_number': 'REGISTRY-02', 'make': 'Honda', 'model': 'Fit'}),
            Call('update_vehicle', {**vehicle, 'changes': {'color': 'Blue'}}),
            Call('search_job_cards', job_args), Call('get_job_card_details', job_args), Call('count_job_cards', {}),
            Call('create_job_card', {**customer, **vehicle, 'complaint': 'Inspect a fictional lamp.'}),
            Call('update_job_card', {**job_args, 'changes': {'notes': 'Fictional-private-body'}}),
            Call('update_job_status', {**job_args, 'status': 'diagnosing'}),
            Call('search_inventory', {'query': 'Oil'}), Call('get_inventory_item', item), Call('count_inventory', {}),
            Call('get_low_stock_items', {}), Call('get_out_of_stock_items', {}),
            Call('create_inventory_item', {'part_name': 'Fictional seal', 'part_number': 'AUDIT-SEAL'}),
            Call('update_inventory_item', {**item, 'changes': {'brand': 'Fictional brand'}}),
            Call('adjust_inventory_stock', {**item, 'direction': 'increase', 'quantity': 2}),
        )

        pending = self.booking(offset=3)
        to_cancel = self.booking(offset=4)
        to_reject = self.booking(offset=5)
        self.verify_many(
            Call('search_bookings', {'query': pending.reference}), Call('count_bookings', {}),
            Call('get_booking_details', {'booking_id': pending.pk}),
            Call('accept_booking', {'booking_id': pending.pk}),
            Call('reject_booking', {'booking_id': to_reject.pk, 'reason': 'Fictional scheduling conflict'}),
            Call('cancel_booking', {'booking_id': to_cancel.pk, 'reason': 'Fictional customer request'}),
            Call('convert_booking', {'booking_id': pending.pk, 'customer_choice': str(job.customer_id), 'vehicle_choice': str(job.vehicle_id)}),
            Call('search_technicians', {}), Call('get_technician_details', technician), Call('count_technicians', {}),
            Call('list_technician_jobs', technician),
            Call('update_technician', {**technician, 'changes': {'experience_years': 3}}),
            Call('assign_technician', {**job_args, **technician}),
            Call('list_repairs', vehicle), Call('get_job_technician', job_args), Call('get_repair_timeline', job_args),
            Call('publish_customer_update', {**job_args, 'message': 'Fictional-private-body progress'}),
            Call('set_estimated_completion', {**job_args, 'estimated_completion': (timezone.now() + timedelta(hours=2)).isoformat()}),
            Call('get_job_parts', job_args),
            Call('set_part_billing_price', {**item, 'billing_unit_price': '205.25'}),
            Call('set_job_parts', {**job_args, **item, 'mode': 'add', 'quantity': 1}),
            Call('get_stock_movements', job_args),
            Call('create_invoice_draft', job_args),
        )
        created_tech = self.verify_tool('create_technician', full_name='Fictional Second Technician', phone='0000001111', specialization='engine')
        self.verify_tool('set_technician_status', technician_id=created_tech['technician']['id'], active=False)
        invoice = Invoice.objects.get(job=job)
        invoice_args = {'invoice_id': invoice.pk}
        self.verify_tool('add_invoice_charge', **invoice_args, charge={'kind': 'labour', 'description': 'Inspection', 'unit_price': '95.25'})
        line = invoice.lines.get()
        self.verify_many(
            Call('correct_invoice_charge', {**invoice_args, 'line_id': line.pk, 'changes': {'unit_price': '105.25'}}),
            Call('set_invoice_discount', {**invoice_args, 'discount': '10'}),
            Call('get_job_invoice', job_args), Call('search_invoices', {}), Call('get_invoice_details', invoice_args),
            Call('issue_invoice', invoice_args),
        )
        payment = self.verify_tool('record_invoice_payment', **invoice_args, amount='100.50', method='cash')
        self.verify_tool('get_invoice_payments', **invoice_args)
        self.verify_tool('get_payment_details', payment_id=payment['payment']['id'])
        invoice.refresh_from_db()
        self.assertEqual(str(invoice.grand_total), '300.50')
        self.assertEqual(str(invoice.outstanding), '200.00')

        pending.refresh_from_db()
        draft = self.verify_tool('create_quotation_draft', job_id=pending.job_card_id)
        quote_args = {'quotation_id': draft['quotation']['id']}
        self.verify_many(
            Call('add_quotation_line', {**quote_args, 'charge': {'kind': 'labour', 'description': 'Inspection', 'unit_price': '95.25'}}),
            Call('set_quotation_discount', {**quote_args, 'discount': '5.25'}),
            Call('search_quotations', {}), Call('count_quotations', {}), Call('get_quotation_details', quote_args),
            Call('send_quotation', quote_args),
        )
        quote = Quotation.objects.get(pk=quote_args['quotation_id'])
        decide_quote(self.customer, quote.job_id, quote.pk, token=preview_quote(quote)['revision_token'], decision='approved', source='portal')
        self.verify_many(Call('convert_quotation_to_draft', quote_args), Call('revise_quotation', quote_args))

        notice = Notification.objects.filter(recipient=self.owner, read_at__isnull=True).first()
        notice_args = {'notification_id': notice.pk}
        self.verify_many(
            Call('list_unread_notifications', {}), Call('count_unread_notifications', {}),
            Call('get_notification_details', notice_args), Call('mark_notifications_read', notice_args),
            Call('get_workshop_summary', {}), Call('get_collections', {}),
            Call('get_operational_report', {'category': 'finance'}), Call('compare_monthly_collections', {}),
            Call('get_business_preferences', {}),
        )
        self.assertEqual(self.checked, set(TOOLS))

    def test_assistant_and_manual_repairs_have_equivalent_stock_and_financial_records(self):
        ai_job = self.job()
        manual_job = JobCard.objects.create(workshop=self.workshop, customer=ai_job.customer, vehicle=ai_job.vehicle,
                                            complaint='Equivalent fictional manual repair')
        args = {'job_id': ai_job.pk}
        charge = {'kind': 'labour', 'description': 'Brake check', 'unit_price': '105.25', 'quantity': 1}
        for status in ('diagnosing', 'in_progress'):
            self.write('update_job_status', {**args, 'status': status})
            manual_job.status = status
            manual_job.save(update_fields=['status'])
        self.write('set_job_parts', {**args, 'item_id': self.item.pk, 'mode': 'add', 'quantity': 1})
        set_job_part_quantity(self.owner, manual_job.pk, item_id=self.item.pk, quantity=1, revision=0, token=uuid4())
        self.write('update_job_status', {**args, 'status': 'completed'})
        manual_job.status = 'completed'
        manual_job.save(update_fields=['status'])

        self.write('create_invoice_draft', args)
        self.write('add_invoice_charge', {**args, 'charge': charge})
        self.write('set_invoice_discount', {**args, 'discount': '5.25'})
        self.write('issue_invoice', args)
        ai_invoice = Invoice.objects.get(job=ai_job)
        manual_invoice, _ = create_invoice(self.owner, manual_job.pk)
        manual_invoice = save_invoice_draft(
            self.owner, manual_job.pk, charges=[{**charge, 'unit_price': Decimal(charge['unit_price'])}],
            discount=Decimal('5.25'), revision=invoice_preview(manual_invoice)['revision'],
        )
        manual_invoice, _ = issue_invoice(self.owner, manual_job.pk, revision=invoice_preview(manual_invoice)['revision'])
        for amount in ('100.25', '199.75'):
            self.write('record_invoice_payment', {'invoice_id': ai_invoice.pk, 'amount': amount, 'method': 'cash'})
            record_payment(self.owner, manual_job.pk, amount=Decimal(amount), method='cash', transaction_reference='', token=uuid4())
        for invoice in (ai_invoice, manual_invoice):
            self.assertEqual((invoice.subtotal, invoice.grand_total, invoice.outstanding),
                             (Decimal('305.25'), Decimal('300.00'), Decimal('0')))
            self.assertEqual(list(invoice.lines.values_list('kind', 'quantity', 'unit_price')),
                             [('labour', 1, Decimal('105.25')), ('part', 1, Decimal('200.00'))])
        self.item.refresh_from_db()
        self.assertEqual(self.item.quantity, 8)
