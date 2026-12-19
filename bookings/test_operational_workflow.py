from datetime import time, timedelta
from decimal import Decimal
from uuid import uuid4

from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from billing.models import Invoice
from inventory.models import InventoryItem
from job_cards.models import JobCard
from vehicles.models import PersonalVehicle, PersonalVehicleAssociation
from workshops.models import Technician, Workshop, WorkshopService
from workshops.operating_hours import WEEKDAYS, WORKSHOP_TIME_ZONE, save_weekly_operating_hours

from .models import ServiceBooking


class BookingRepairBillingWorkflowTests(TestCase):
    def test_booking_to_paid_invoice_and_service_history(self):
        owner = User.objects.create_user(username='workflow-owner', role=User.Role.WORKSHOP_ADMIN)
        workshop = Workshop.objects.create(
            owner=owner, name='Fictional Workflow Workshop', is_discoverable=True, latitude=Decimal('23.77'), longitude=Decimal('90.40'),
        )
        save_weekly_operating_hours(workshop, {day: {'is_closed': False, 'opens_at': time(9), 'closes_at': time(18)} for day in WEEKDAYS})
        service = WorkshopService.objects.create(workshop=workshop, name='Fictional brake check', category='brakes',
                                                pricing_type='fixed', base_price=Decimal('875.50'), duration_minutes=45)
        item = InventoryItem.objects.create(workshop=workshop, part_name='Brake pad', part_number='FLOW-PAD', quantity=10,
                                            billing_unit_price=Decimal('205.25'), unit_price=Decimal('111.11'))
        tech = Technician.objects.create(workshop=workshop, full_name='Example Technician', phone='0000000099', specialization='general')
        owner_client = Client()
        owner_client.force_login(owner)
        password = 'Workflow!Example-2396'
        self.assertEqual(self.client.post(reverse('accounts:register'), {
            'username': 'workflow-customer', 'first_name': 'Casey', 'last_name': 'Example', 'email': 'casey@example.com',
            'password1': password, 'password2': password,
        }).status_code, 302)
        account = User.objects.get(username='workflow-customer')
        self.assertRedirects(self.client.post(reverse('accounts:login'), {
            'username': account.username, 'password': password, 'account_type': 'customer',
        }), reverse('customer_portal:dashboard'))
        self.assertEqual(self.client.post(reverse('customer_portal:garage_add'), {
            'registration_number': 'FLOW-001', 'make': 'Toyota', 'model': 'Corolla', 'year': 2022, 'color': 'Blue',
        }).status_code, 302)
        personal = PersonalVehicle.objects.get(owner=account)
        self.assertContains(self.client.get(reverse('customer_portal:workshop_discovery'), {'q': 'Fictional Workflow'}), workshop.name)
        day = timezone.localdate(timezone=WORKSHOP_TIME_ZONE) + timedelta(days=2)
        self.assertEqual(self.client.post(reverse('customer_portal:book_workshop', args=[workshop.pk]), {
            'service': service.pk, 'personal_vehicle': personal.pk, 'contact_name': 'Casey Example',
            'contact_phone': '0000000000', 'contact_email': account.email, 'appointment_date': day.isoformat(),
            'appointment_time': '09:00', 'complaint': 'Fictional brake noise', 'submission_token': uuid4(),
        }).status_code, 302)
        booking = ServiceBooking.objects.get(customer=account)
        self.assertEqual(booking.base_price, Decimal('875.50'))
        self.assertEqual(owner_client.post(reverse('workshops:booking_accept', args=[booking.pk]), {'confirmed': 'on'}).status_code, 302)
        convert = reverse('workshops:booking_convert', args=[booking.pk])
        data = {'confirmed': 'on', 'customer': 'new', 'vehicle': 'new'}
        for _ in range(2):
            self.assertEqual(owner_client.post(convert, data).status_code, 302)
        booking.refresh_from_db()
        job = JobCard.objects.get()
        self.assertEqual(booking.job_card, job)
        self.assertEqual((job.customer.account, job.vehicle), (account, PersonalVehicleAssociation.objects.get(personal_vehicle=personal).workshop_vehicle))
        self.assertEqual(owner_client.post(reverse('job_cards:edit', args=[job.pk]), {
            'complaint': job.complaint, 'status': job.status, 'technician': tech.pk,
            'diagnosis': 'Private finding', 'notes': 'Private note', 'estimated_completion': f'{day.isoformat()}T16:30',
        }).status_code, 302)
        customer_repair = reverse('customer_portal:repair_detail', args=[job.pk])
        for status, label in (('diagnosing', 'Diagnosing'), ('in_progress', 'In Progress')):
            self.assertEqual(owner_client.post(reverse('job_cards:status', args=[job.pk]), {'status': status}).status_code, 302)
            self.assertContains(self.client.get(customer_repair), label)
        self.assertEqual(owner_client.post(reverse('job_cards:parts', args=[job.pk]), {
            'item_id': item.pk, 'quantity': 2, 'revision': 0, 'token': uuid4(),
        }).status_code, 302)
        item.refresh_from_db()
        self.assertEqual(item.quantity, 8)
        self.assertEqual(owner_client.post(reverse('job_cards:progress', args=[job.pk]), {
            'message': 'The new brake pads are installed.', 'token': uuid4(),
        }).status_code, 302)
        repair = self.client.get(customer_repair)
        self.assertContains(repair, 'The new brake pads are installed.')
        for private in ('Private finding', 'Private note', tech.phone):
            self.assertNotContains(repair, private)
        self.assertEqual(owner_client.post(reverse('job_cards:status', args=[job.pk]), {'status': 'completed'}).status_code, 302)
        self.assertEqual(owner_client.post(reverse('billing:create', args=[job.pk])).status_code, 302)
        invoice = Invoice.objects.get(job=job)
        edit = reverse('billing:edit', args=[invoice.pk])
        draft = owner_client.get(edit)
        self.assertEqual(draft.context['preview']['subtotal'], Decimal('410.50'))
        self.assertEqual(owner_client.post(edit, {
            'revision': draft.context['form'].initial['revision'], 'discount': '10.50', 'form-TOTAL_FORMS': 1, 'form-INITIAL_FORMS': 0,
            'form-0-kind': 'labour', 'form-0-description': 'Brake labour', 'form-0-quantity': 1, 'form-0-unit_price': '150.00',
        }).status_code, 302)
        revised = owner_client.get(reverse('billing:detail', args=[invoice.pk]))
        self.assertEqual(revised.context['preview']['total'], Decimal('550.00'))
        self.assertRedirects(owner_client.post(reverse('billing:issue', args=[invoice.pk]), {
            'revision': revised.context['issue_form'].initial['revision'],
        }), reverse('billing:detail', args=[invoice.pk]))
        invoice.refresh_from_db()
        self.assertEqual(invoice.booking_reference, booking.reference)
        self.assertEqual(invoice.payment_status, Invoice.PaymentStatus.UNPAID)
        for amount, outstanding in [('200.00', '350.00'), ('350.00', '0.00')]:
            payment = owner_client.post(reverse('billing:payment', args=[invoice.pk]), {
                'method': 'cash', 'amount': amount, 'token': uuid4(),
            })
            self.assertEqual(payment.status_code, 302)
            self.assertEqual(invoice.outstanding, Decimal(outstanding))
        item.refresh_from_db()
        job.refresh_from_db()
        self.assertEqual((item.quantity, job.status, invoice.payment_status), (8, 'completed', Invoice.PaymentStatus.PAID))
        portal_invoice = reverse('customer_portal:invoice_detail', args=[invoice.pk])
        portal_response = self.client.get(portal_invoice)
        self.assertContains(portal_response, 'BDT 550.00')
        self.assertContains(portal_response, 'BDT 0.00')
        self.assertNotContains(portal_response, '111.11')
        dashboard = self.client.get(reverse('customer_portal:dashboard'))
        self.assertContains(dashboard, customer_repair)
        self.assertEqual(dashboard.context['history_page'].paginator.count, 1)
        self.assertContains(self.client.get(reverse('customer_portal:invoice_print', args=[invoice.pk])), invoice.reference)
