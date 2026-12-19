from datetime import date, datetime, time, timedelta, timezone as utc_timezone
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from google.genai import types

from accounts.models import User
from billing.models import Invoice, Payment
from bookings.conversion import convert_booking
from bookings.models import ServiceBooking
from bookings.services import Status, appointment_in_dhaka, create_booking, decide_booking
from customers.models import WorkshopCustomer
from inventory.models import InventoryItem
from job_cards.models import JobCard, JobPartUsage, JobStockMovement, JobTimelineEvent
from vehicles.models import PersonalVehicle, Vehicle
from workshops.models import Technician, Workshop, WorkshopService
from workshops.operating_hours import WEEKDAYS, WORKSHOP_TIME_ZONE, save_weekly_operating_hours

from .agent import SESSION_KEY, run_turn
from .gemini_tools import declarations, provider_result
from .models import ToolConfirmation
from .test_agent import model_reply, tool_call
from .tools import LEGACY_TOOLS, TOOLS, confirm_tool, execute_tool


class OperationalAssistantFixture(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username='ai-ops-owner', role=User.Role.WORKSHOP_ADMIN)
        cls.outsider = User.objects.create_user(username='ai-ops-other', role=User.Role.WORKSHOP_ADMIN)
        cls.customer = User.objects.create_user(username='ai-ops-customer')
        cls.other_customer = User.objects.create_user(username='ai-ops-unlinked')
        cls.workshop = Workshop.objects.create(owner=cls.owner, name='Fictional Assistant Garage', is_discoverable=True,
                                               latitude=Decimal('23.7'), longitude=Decimal('90.4'))
        cls.other_workshop = Workshop.objects.create(owner=cls.outsider, name='Separate Assistant Garage')
        save_weekly_operating_hours(cls.workshop, {day: {'is_closed': False, 'opens_at': time(9), 'closes_at': time(18)} for day in WEEKDAYS})
        cls.service = WorkshopService.objects.create(workshop=cls.workshop, name='Brake test', category='brakes',
                                                     pricing_type='fixed', base_price=Decimal('875.50'), duration_minutes=30)
        cls.personal = PersonalVehicle.objects.create(owner=cls.customer, make='Toyota', model='Corolla', registration_number='AI-OPS-PERSONAL')
        cls.item = InventoryItem.objects.create(workshop=cls.workshop, part_name='Oil filter', part_number='DEMO-FILTER',
                                               quantity=10, unit_price=Decimal('119.99'), billing_unit_price=Decimal('200.00'))
        cls.tech = Technician.objects.create(workshop=cls.workshop, full_name='Karim Example', phone='0000000000', specialization='electrical')
        cls.foreign_tech = Technician.objects.create(workshop=cls.other_workshop, full_name='Foreign Technician',
                                                    phone='0000000000', specialization='electrical')
        cls.foreign_item = InventoryItem.objects.create(workshop=cls.other_workshop, part_name='Foreign Part', part_number='OTHER',
                                                       quantity=9, billing_unit_price=Decimal('1.00'))

    def setUp(self):
        self.use_settings = self.settings(GEMINI_ALLOWED_WORKSHOP_IDS=str(self.workshop.pk), GEMINI_API_KEY='fictional-mock-only',
                                          GEMINI_WEB_REQUESTS_PER_MINUTE='60')
        self.use_settings.enable()
        self.addCleanup(self.use_settings.disable)

    def booking(self, *, offset=2):
        day = timezone.localdate(timezone=WORKSHOP_TIME_ZONE) + timedelta(days=offset)
        return create_booking(
            self.customer, workshop_id=self.workshop.pk, service_id=self.service.pk, vehicle_id=self.personal.pk,
            appointment_at=appointment_in_dhaka(day, time(10)), submission_token=uuid4(), contact_name='Fictional Customer',
            contact_phone='0000000000', contact_email='fiction@example.com', complaint='Check the fictional brakes.',
        )

    def job(self):
        booking = self.booking()
        decide_booking(self.owner, booking.pk, Status.ACCEPTED)
        return convert_booking(self.owner, booking.pk, customer_choice='new', vehicle_choice='new')[0]

    def tool(self, name, args=None, *, user=None):
        return execute_tool(user or self.owner, name, args or {})

    def confirm(self, reply, *, owner=None, operation=None):
        grant = reply['confirmation']
        return confirm_tool(owner or self.owner, grant['id'], operation or grant['operation'], approved=True)

    def write(self, name, args):
        reply = self.tool(name, args)
        self.assertEqual(reply['code'], 'confirmation_required', (name, reply))
        committed = self.confirm(reply)
        self.assertEqual(committed['code'], 'ok', (name, committed))
        return committed['data']


class OperationalAssistantToolsTests(OperationalAssistantFixture):
    def test_every_tool_has_a_valid_schema_and_only_authorized_actions_are_declared(self):
        specs = list(declarations())
        self.assertEqual((len(LEGACY_TOOLS), len(TOOLS), len(specs)), (20, 63, 63))
        for tool in specs:
            self.assertLessEqual(len(tool.name), 32)
            payload = tool.model_dump(mode='json', exclude_none=True)
            self.assertNotIn('', (payload.get('name'), payload.get('description')))
            self.assertNotIn(tool.name, {'confirm_tool', 'cancel_tool'})
        for name in TOOLS:
            self.assertIsNotNone(TOOLS[name].parameters)

    def test_vehicle_customer_link_is_fixed_and_service_history_is_scoped(self):
        job = self.job()
        customer = job.customer
        self.assertEqual(self.tool('get_vehicle_details', {'vehicle_id': job.vehicle_id})['data']['vehicle']['customer']['id'], customer.pk)
        self.assertEqual(self.tool('count_vehicles')['data']['count'], 1)
        self.assertEqual(self.tool('get_vehicle_active_repairs', {'vehicle_id': job.vehicle_id})['data']['matches'][0]['id'], job.pk)
        stored = self.write('register_vehicle', {'customer_id': customer.pk, 'registration_number': 'AI-SECOND', 'make': 'Honda', 'model': 'Fit'})
        vehicle_id = stored['vehicle']['id']
        self.write('update_vehicle', {'vehicle_id': vehicle_id, 'changes': {'year': 2022, 'color': 'Blue'}})
        vehicle = Vehicle.objects.get(pk=vehicle_id)
        self.assertEqual((vehicle.customer_id, vehicle.workshop_id, vehicle.year), (customer.pk, self.workshop.pk, 2022))
        self.assertEqual(self.tool('update_vehicle', {'vehicle_id': vehicle_id, 'changes': {'customer_id': customer.pk}})['code'], 'invalid_input')
        JobCard.objects.filter(pk=job.pk).update(status=JobCard.Status.COMPLETED, completed_at=timezone.now())
        self.assertEqual(self.tool('get_vehicle_service_history', {'vehicle_id': job.vehicle_id})['data']['matches'][0]['id'], job.pk)
        self.assertEqual(self.tool('get_vehicle_details', {'vehicle_id': vehicle_id}, user=self.outsider)['code'], 'not_found')

    def test_booking_choices_stale_availability_and_transitions(self):
        booking = self.booking(offset=1)
        self.assertEqual(self.tool('count_bookings', {'status': 'pending'})['data']['counts']['pending'], 1)
        self.assertEqual(self.tool('search_bookings', {'day': 'tomorrow', 'status': 'pending'})['data']['matches'][0]['id'], booking.pk)
        self.assertEqual(self.tool('get_booking_details', {'query': booking.reference})['data']['booking']['estimated_price'], '875.50')
        self.assertEqual(self.tool('get_booking_details', {'booking_id': booking.pk}, user=self.outsider)['code'], 'not_found')
        preview = self.tool('accept_booking', {'booking_id': booking.pk})
        self.service.is_active = False
        self.service.save(update_fields=['is_active'])
        self.assertEqual(self.confirm(preview)['code'], 'invalid_input')
        booking.refresh_from_db()
        self.assertEqual(booking.status, Status.PENDING)
        self.service.is_active = True
        self.service.save(update_fields=['is_active'])
        self.write('accept_booking', {'booking_id': booking.pk})
        for name in ('Fictional link A', 'Fictional link B'):
            WorkshopCustomer.objects.create(workshop=self.workshop, account=self.customer, full_name=name, phone='0000000000')
        choices = self.tool('convert_booking', {'booking_id': booking.pk})
        self.assertEqual(choices['code'], 'selection_required')
        self.assertEqual(len(choices['data']['customer_choices']), 2)
        self.assertFalse(JobCard.objects.exists())
        chosen = choices['data']['customer_choices'][0]['choice']
        self.write('convert_booking', {'booking_id': booking.pk, 'customer_choice': chosen, 'vehicle_choice': 'new'})
        self.assertEqual(self.tool('convert_booking', {'booking_id': booking.pk})['code'], 'no_changes')
        self.assertEqual(JobCard.objects.count(), 1)
        reject = self.booking(offset=3)
        self.assertEqual(self.tool('reject_booking', {'booking_id': reject.pk, 'reason': ' '})['code'], 'missing_fields')
        self.write('reject_booking', {'booking_id': reject.pk, 'reason': 'Please choose another service.'})
        cancel = self.booking(offset=4)
        self.write('cancel_booking', {'booking_id': cancel.pk, 'reason': 'Fictional appointment withdrawn.'})
        cancel.refresh_from_db()
        reject.refresh_from_db()
        self.assertEqual((reject.status, cancel.status), (Status.REJECTED, Status.CANCELLED))

    def test_technicians_assignment_workload_removal_and_privacy(self):
        job = self.job()
        tech = self.write('create_technician', {'full_name': 'Fictional Technician', 'phone': '0000000000', 'specialization': 'engine'})['technician']
        self.write('update_technician', {'technician_id': tech['id'], 'changes': {'experience_years': 9}})
        self.assertEqual(self.tool('get_technician_details', {'technician_id': tech['id']})['data']['technician']['experience_years'], 9)
        self.assertEqual(self.tool('get_technician_details', {'technician_id': self.foreign_tech.pk})['code'], 'not_found')
        report = self.tool('search_technicians', {'specialization': 'electrical', 'sort': 'workload'})
        self.assertIn('Physical availability is unknown', report['message'])
        self.assertEqual(self.tool('count_technicians')['data']['count'], 2)
        self.assertEqual(self.tool('list_repairs', {'view': 'unassigned'})['data']['matches'][0]['id'], job.pk)
        self.write('assign_technician', {'job_id': job.pk, 'technician_query': 'Karim'})
        self.assertEqual(self.tool('get_job_technician', {'job_id': job.pk})['data']['technician']['id'], self.tech.pk)
        self.assertEqual(self.tool('list_technician_jobs', {'technician_id': self.tech.pk})['data']['matches'][0]['id'], job.pk)
        self.write('set_technician_status', {'technician_id': self.tech.pk, 'active': False})
        self.write('assign_technician', {'job_id': job.pk, 'technician_id': tech['id']})
        self.assertEqual(self.tool('assign_technician', {'job_id': job.pk, 'technician_id': self.tech.pk})['code'], 'invalid_input')
        self.write('assign_technician', {'job_id': job.pk, 'remove': True})
        self.assertEqual(list(job.timeline_events.exclude(kind='created').values_list('kind', flat=True)), ['assigned', 'reassigned', 'unassigned'])

    def test_parts_modes_price_snapshots_and_stale_approvals(self):
        job = self.job()
        args = {'job_id': job.pk, 'item_id': self.item.pk}
        self.assertEqual(self.tool('set_job_parts', {**args, 'item_id': self.foreign_item.pk, 'mode': 'add', 'quantity': 1})['code'], 'not_found')
        InventoryItem.objects.filter(pk=self.item.pk).update(billing_unit_price=None)
        self.assertEqual(self.tool('set_job_parts', {**args, 'mode': 'add', 'quantity': 1})['code'], 'billing_price_required')
        self.write('set_part_billing_price', {'item_id': self.item.pk, 'billing_unit_price': '200.00'})
        self.write('set_job_parts', {**args, 'mode': 'add', 'quantity': 2})
        preview = self.tool('set_job_parts', {**args, 'mode': 'return', 'quantity': 1})
        self.assertEqual(preview['data']['preview']['parts_total'], '200.00')
        self.assertEqual(preview['data']['preview']['stock_after'], 9)
        self.write('set_job_parts', {**args, 'mode': 'set', 'quantity': 3})
        self.assertEqual(self.confirm(preview)['code'], 'stale_confirmation')
        self.assertEqual(self.confirm(preview)['code'], 'confirmation_used')
        self.assertEqual(self.tool('set_job_parts', {**args, 'mode': 'return', 'quantity': 4})['code'], 'invalid_input')
        self.write('set_job_parts', {**args, 'mode': 'return', 'quantity': 2})
        self.item.refresh_from_db()
        self.assertEqual(self.item.quantity, 9)
        self.assertEqual(self.tool('get_job_parts', {'job_id': job.pk})['data']['parts_total'], '200.00')
        movements = self.tool('get_stock_movements', {'item_id': self.item.pk})['data']['matches']
        self.assertEqual([row['issued_after'] for row in movements], [1, 3, 2])

    def test_timeline_estimates_and_part_failure_rollback(self):
        job = self.job()
        change = (timezone.now() - timedelta(hours=2)).isoformat()
        self.write('set_estimated_completion', {'job_id': job.pk, 'estimated_completion': change})
        self.assertEqual(self.tool('list_repairs', {'view': 'overdue'})['data']['matches'][0]['id'], job.pk)
        self.write('publish_customer_update', {'job_id': job.pk, 'message': '<script>Fictional status</script>'})
        timeline = self.tool('get_repair_timeline', {'job_id': job.pk})
        self.assertEqual(timeline['data']['matches'][0]['update'], '<script>Fictional status</script>')
        self.assertTrue(timeline['data']['matches'][0]['customer_visible'])
        proposal = self.tool('set_job_parts', {'job_id': job.pk, 'item_id': self.item.pk, 'mode': 'add', 'quantity': 1})
        from django.db import DatabaseError
        with patch.object(JobTimelineEvent.objects, 'create', side_effect=DatabaseError('fictional rollback')):
            self.assertEqual(self.confirm(proposal)['code'], 'database_error')
        self.item.refresh_from_db()
        self.assertEqual(self.item.quantity, 10)
        self.assertFalse(JobPartUsage.objects.exists())
        self.assertFalse(JobStockMovement.objects.exists())

    def test_invoice_revision_corrections_discounts_and_payments(self):
        job = self.job()
        self.write('set_job_parts', {'job_id': job.pk, 'item_id': self.item.pk, 'mode': 'add', 'quantity': 1})
        invoice_id = self.write('create_invoice_draft', {'job_id': job.pk})['invoice']['id']
        args = {'invoice_id': invoice_id}
        self.assertEqual(self.tool('search_invoices', {'status': 'draft'})['data']['matches'][0]['id'], invoice_id)
        self.write('add_invoice_charge', {**args, 'charge': {'description': 'Test labour', 'kind': 'labour', 'unit_price': '300.00'}})
        modified = self.write('add_invoice_charge', {**args, 'charge': {'description': 'Test service', 'kind': 'service', 'unit_price': '45.00'}})
        service_line = next(row for row in modified['invoice']['lines'] if row['description'] == 'Test service')
        self.write('correct_invoice_charge', {**args, 'line_id': service_line['line_id'], 'changes': {'unit_price': '50.00'}})
        preview = self.tool('issue_invoice', args)
        self.write('set_invoice_discount', {**args, 'discount': '50.00'})
        self.assertNotEqual(self.confirm(preview)['code'], 'ok')
        details = self.tool('get_job_invoice', {'job_id': job.pk})['data']['invoice']
        self.assertEqual((details['subtotal'], details['total'], len(details['lines'])), ('550.00', '500.00', 3))
        self.assertEqual(self.tool('get_invoice_details', args)['data']['invoice']['id'], invoice_id)
        self.write('issue_invoice', args)
        self.assertEqual(self.tool('search_invoices', {'status': 'unpaid'})['data']['matches'][0]['id'], invoice_id)
        self.assertEqual(self.tool('set_invoice_discount', {**args, 'discount': '1.00'})['code'], 'invalid_input')
        self.assertEqual(self.tool('set_job_parts', {'job_id': job.pk, 'item_id': self.item.pk, 'mode': 'return', 'quantity': 1})['code'], 'invalid_input')
        overpayment = self.tool('record_invoice_payment', {**args, 'amount': '501.00', 'method': 'cash'})
        self.assertEqual(overpayment['code'], 'invalid_input')
        stale = self.tool('record_invoice_payment', {**args, 'amount': '75.00', 'method': 'cash'})
        self.write('record_invoice_payment', {**args, 'amount': '200.00', 'method': 'cash'})
        self.assertEqual(self.confirm(stale)['code'], 'stale_confirmation')
        self.assertEqual(self.tool('search_invoices', {'status': 'partial'})['data']['matches'][0]['outstanding'], '300.00')
        paid = self.write('record_invoice_payment', {**args, 'amount': 'full', 'method': 'card'})
        self.assertEqual(self.tool('get_payment_details', {'payment_id': paid['payment']['id']})['data']['payment']['amount'], '300.00')
        self.assertEqual(self.tool('get_invoice_payments', args)['data']['invoice']['outstanding'], '0.00')
        self.assertEqual(self.tool('search_invoices', {'status': 'paid'})['data']['matches'][0]['id'], invoice_id)
        self.assertNotIn('matches', self.tool('get_payment_details', {'payment_id': paid['payment']['id']}, user=self.outsider)['data'])
        collections = self.tool('get_collections', {'period': 'month'})['data']
        self.assertEqual(collections['summary']['collected_in_period'], '500.00')
        self.assertCountEqual([row['payment_method'] for row in collections['payment_methods']], ['Cash', 'Card'])

    def test_collections_use_dhaka_midnight_and_payment_date(self):
        job = self.job()
        invoice_id = self.write('create_invoice_draft', {'job_id': job.pk})['invoice']['id']
        self.write('add_invoice_charge', {'invoice_id': invoice_id, 'charge': {
            'description': 'Boundary test', 'kind': 'labour', 'unit_price': '200.00',
        }})
        self.write('issue_invoice', {'invoice_id': invoice_id})
        for amount, timestamp in (
            ('50.00', datetime(2026, 1, 1, 17, 59, tzinfo=utc_timezone.utc)),
            ('100.00', datetime(2026, 1, 1, 18, 0, tzinfo=utc_timezone.utc)),
        ):
            payment = self.write('record_invoice_payment', {'invoice_id': invoice_id, 'amount': amount, 'method': 'cash'})
            Payment.objects.filter(pk=payment['payment']['id']).update(created_at=timestamp)
        with patch('assistant.reporting_tools.today', return_value=date(2026, 1, 2)):
            self.assertEqual(self.tool('get_collections', {'period': 'today'})['data']['summary']['collected_in_period'], '100.00')
        explicit = self.tool('get_collections', {'date_from': '2026-01-01', 'date_to': '2026-01-01'})
        self.assertEqual(explicit['data']['summary']['collected_in_period'], '50.00')

    def test_parts_grants_reject_forged_operations_expiry_and_cross_workshop_approval(self):
        job = self.job()
        proposed = self.tool('set_job_parts', {'job_id': job.pk, 'item_id': self.item.pk, 'mode': 'add', 'quantity': 1})
        self.assertEqual(self.confirm(proposed, owner=self.outsider)['code'], 'invalid_confirmation')
        operation = {**proposed['confirmation']['operation'], 'token': str(uuid4())}
        self.assertEqual(self.confirm(proposed, operation=operation)['code'], 'confirmation_mismatch')
        ToolConfirmation.objects.filter(pk=proposed['confirmation']['id']).update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.confirm(proposed)['code'], 'confirmation_expired')
        self.assertFalse(JobStockMovement.objects.exists())

    def test_local_payment_reference_is_not_sent_or_returned_to_the_provider(self):
        job = self.job()
        invoice_id = self.write('create_invoice_draft', {'job_id': job.pk})['invoice']['id']
        args = {'invoice_id': invoice_id}
        self.write('add_invoice_charge', {**args, 'charge': {'description': 'Demo labour', 'kind': 'labour', 'unit_price': '300.00'}})
        self.write('issue_invoice', args)
        invoice = Invoice.objects.get(pk=invoice_id)
        session = {}
        private = 'PRIVATE-BKASH-REFERENCE'
        with patch('assistant.agent.gemini_connection') as gemini:
            proposed = run_turn(self.owner, session, f'Record 200 bkash for invoice {invoice.reference} reference {private}')
            self.assertEqual(proposed['code'], 'confirmation_required')
            self.assertNotIn(private, str(proposed))
            pending = session[SESSION_KEY]['pending']
            self.assertEqual(pending['grant']['operation']['transaction_reference'], private)
            self.assertEqual(pending['turn'], [])
            gemini.assert_not_called()
        committed = confirm_tool(self.owner, pending['grant']['id'], pending['grant']['operation'], approved=True)
        self.assertNotIn(private, str(provider_result(committed)))
        self.assertEqual(invoice.payments.get().transaction_reference, private)
        self.assertEqual(self.tool('record_invoice_payment', {**args, 'amount': '1', 'method': 'cash', 'transaction_reference': private})['code'], 'invalid_input')


class OperationalAssistantWebsiteFlowTests(OperationalAssistantFixture):
    def setUp(self):
        super().setUp()
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(self.owner)
        self.client.get(reverse('workshops:dashboard'))
        self.csrf = self.client.cookies[settings.CSRF_COOKIE_NAME].value
        patcher = patch('assistant.gemini_client.genai.Client')
        self.sdk = patcher.start()
        self.addCleanup(patcher.stop)
        self.generate = self.sdk.return_value.__enter__.return_value.models.generate_content

    def post(self, route, body):
        return self.client.post(reverse(f'assistant:{route}'), body, content_type='application/json', HTTP_X_CSRFTOKEN=self.csrf).json()

    def mock_turn(self, text, name, args):
        self.generate.side_effect = [model_reply(tool_call(name, args)), model_reply(types.Part(text='Review the results on screen.'))]
        return self.post('chat', {'command': text})

    def stage(self, text, name, args, check):
        proposed = self.mock_turn(text, name, args)
        self.assertEqual(proposed['code'], 'confirmation_required', proposed)
        check(False)
        self.assertEqual(self.post('chat', {'command': 'yes'})['code'], 'confirmation_required')
        revision = proposed['state']['revision']
        self.assertEqual(self.post('confirm', {'revision': revision - 1})['code'], 'stale_preview')
        result = self.post('confirm', {'revision': revision})
        self.assertEqual(result['code'], 'ok', result)
        check(True)
        self.assertEqual(self.post('confirm', {'revision': revision})['code'], 'stale_preview')
        return result

    def test_booking_to_paid_invoice_through_assistant_with_customer_portal_verification(self):
        booking = self.booking()
        found = self.post('chat', {'command': 'Find a pending booking'})
        self.assertEqual(found['code'], 'ok')
        self.generate.assert_not_called()
        self.assertIn(booking.reference, str(found))
        self.stage('Accept that booking', 'accept_booking', {'booking_id': booking.pk},
                   lambda done: self.assertEqual(ServiceBooking.objects.get(pk=booking.pk).status, 'accepted' if done else 'pending'))
        self.stage('Convert that booking', 'convert_booking', {'booking_id': booking.pk},
                   lambda done: self.assertEqual(JobCard.objects.count(), int(done)))
        job = JobCard.objects.get()
        self.stage('Assign this job to Karim', 'assign_technician', {'job_id': job.pk, 'technician_query': 'Karim'},
                   lambda done: self.assertEqual(JobCard.objects.get(pk=job.pk).technician_id, self.tech.pk if done else None))
        self.stage('Start diagnosis on this job card', 'update_job_status', {'job_id': job.pk, 'status': 'diagnosing'},
                   lambda done: self.assertEqual(JobCard.objects.get(pk=job.pk).status, 'diagnosing' if done else 'pending'))
        self.stage('Issue two parts to this job card', 'set_job_parts', {'job_id': job.pk, 'item_id': self.item.pk, 'mode': 'add', 'quantity': 2},
                   lambda done: self.assertEqual(InventoryItem.objects.get(pk=self.item.pk).quantity, 8 if done else 10))
        self.stage('Return one part on this job card', 'set_job_parts', {'job_id': job.pk, 'item_id': self.item.pk, 'mode': 'return', 'quantity': 1},
                   lambda done: self.assertEqual(InventoryItem.objects.get(pk=self.item.pk).quantity, 9 if done else 8))
        self.stage('Publish a customer progress update for the job card', 'publish_customer_update',
                   {'job_id': job.pk, 'message': 'The fictional inspection was completed.'},
                   lambda done: self.assertEqual(job.timeline_events.filter(kind='progress').exists(), done))
        self.stage('Complete the repair', 'update_job_status', {'job_id': job.pk, 'status': 'completed'},
                   lambda done: self.assertEqual(JobCard.objects.get(pk=job.pk).status, 'completed' if done else 'diagnosing'))
        self.stage('Create an invoice draft for this job card', 'create_invoice_draft', {'job_id': job.pk},
                   lambda done: self.assertEqual(Invoice.objects.filter(job=job).count(), int(done)))
        invoice = Invoice.objects.get(job=job)
        self.stage('Add approved labour to this invoice', 'add_invoice_charge', {
            'invoice_id': invoice.pk, 'charge': {'kind': 'labour', 'unit_price': '400.00', 'description': 'Approved fictional labour'},
        }, lambda done: self.assertEqual(invoice.lines.count(), int(done)))
        self.stage('Apply a 50 taka discount to this invoice', 'set_invoice_discount', {'invoice_id': invoice.pk, 'discount': '50.00'},
                   lambda done: self.assertEqual(Invoice.objects.get(pk=invoice.pk).discount, Decimal('50.00') if done else Decimal('0')))
        self.stage('Issue this invoice', 'issue_invoice', {'invoice_id': invoice.pk},
                   lambda done: self.assertEqual(Invoice.objects.get(pk=invoice.pk).is_issued, done))
        invoice.refresh_from_db()
        self.assertEqual((invoice.grand_total, invoice.booking_reference), (Decimal('550.00'), booking.reference))
        self.stage('Record partial cash payment for this invoice', 'record_invoice_payment', {'invoice_id': invoice.pk, 'amount': '200.00', 'method': 'cash'},
                   lambda done: self.assertEqual(invoice.outstanding, Decimal('350.00') if done else Decimal('550.00')))
        self.stage('Record the remaining payment by card', 'record_invoice_payment', {'invoice_id': invoice.pk, 'amount': 'full', 'method': 'card'},
                   lambda done: self.assertEqual(invoice.outstanding, Decimal('0.00') if done else Decimal('350.00')))
        previous = self.generate.call_count
        summary = self.post('chat', {'command': "Give me today's workshop report"})
        self.assertEqual(summary['code'], 'ok')
        self.assertEqual(self.generate.call_count, previous)
        stats = summary['state']['messages'][-1]['sections'][0]['rows'][0]
        self.assertEqual((stats['collected_in_period'], stats['outstanding_all_invoices'], stats['completed_repairs']), ('550.00', '0.00', 1))
        self.assertEqual((stats['parts_issued'], stats['parts_returned']), (2, 1))
        customer_browser = Client()
        customer_browser.force_login(self.customer)
        portal = customer_browser.get(reverse('customer_portal:repair_detail', args=[job.pk]))
        self.assertContains(portal, 'The fictional inspection was completed.')
        dashboard = customer_browser.get(reverse('customer_portal:dashboard'))
        self.assertEqual(dashboard.context['history_page'].paginator.count, 1)
        self.assertContains(customer_browser.get(reverse('customer_portal:invoice_detail', args=[invoice.pk])), '550.00')
        customer_browser.force_login(self.other_customer)
        self.assertEqual(customer_browser.get(reverse('customer_portal:invoice_detail', args=[invoice.pk])).status_code, 404)

    def test_context_follows_vehicle_job_part_and_technician_without_guessing(self):
        job = self.job()
        self.write('assign_technician', {'job_id': job.pk, 'technician_id': self.tech.pk})
        found = self.mock_turn('Find the Toyota vehicle', 'search_vehicles', {'make': 'Toyota'})
        self.assertEqual(found['code'], 'ok')
        calls = self.generate.call_count
        repair = self.post('chat', {'command': 'Show its current repair'})
        self.assertEqual(repair['code'], 'ok')
        self.assertIn(job.reference, str(repair))
        proposed = self.post('chat', {'command': 'Add two oil filters to it'})
        self.assertEqual(proposed['code'], 'confirmation_required', proposed)
        self.assertEqual(proposed['state']['pending']['preview']['issued_after'], 2)
        self.assertEqual(self.post('confirm', {'revision': proposed['state']['revision']})['code'], 'ok')
        assigned = self.post('chat', {'command': "Who's assigned?"})
        self.assertEqual(assigned['code'], 'ok')
        self.assertIn(self.tech.full_name, str(assigned))
        tech = self.post('chat', {'command': 'Show that technician'})
        self.assertEqual(tech['code'], 'ok')
        self.assertEqual(self.generate.call_count, calls)
        self.assertEqual(self.post('chat', {'command': 'Show that payment'})['code'], 'context_required')

    def test_model_cannot_choose_between_booking_links_even_with_valid_ids(self):
        booking = self.booking()
        decide_booking(self.owner, booking.pk, Status.ACCEPTED)
        for name in ('Fictional choice A', 'Fictional choice B'):
            WorkshopCustomer.objects.create(workshop=self.workshop, account=self.customer, full_name=name, phone='0000000000')
        picked = str(self.workshop.customers.first().pk)
        before = ToolConfirmation.objects.count()
        reply = self.mock_turn(f'Convert booking {booking.reference}', 'convert_booking', {
            'booking_id': booking.pk, 'customer_choice': picked, 'vehicle_choice': 'new',
        })
        self.assertEqual(reply['code'], 'selection_required')
        self.assertIsNone(reply['state']['pending'])
        self.assertEqual(ToolConfirmation.objects.count(), before)
        selected = self.post('chat', {'command': f'Convert booking {booking.reference} with customer {picked} and vehicle new'})
        self.assertEqual(selected['code'], 'confirmation_required')
        self.assertEqual(self.post('confirm', {'revision': selected['state']['revision']})['code'], 'ok')
        self.assertEqual(JobCard.objects.get().customer_id, int(picked))

    def test_routing_narrows_the_catalog_and_does_not_expose_approval_actions(self):
        self.mock_turn('Search bookings for brake service', 'search_bookings', {'query': 'brake'})
        config = self.generate.call_args_list[0].kwargs['config']
        names = {item.name for item in config.tools[0].function_declarations}
        self.assertIn('search_bookings', names)
        self.assertNotIn('record_invoice_payment', names)
        self.assertNotIn('confirm_tool', names)
        self.assertLess(len(names), len(TOOLS))
