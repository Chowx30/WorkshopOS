from datetime import time, timedelta
from decimal import Decimal
from uuid import uuid4

from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from billing.models import Invoice
from billing.services import invoice_preview, issue_invoice, record_payment
from bookings.models import ServiceBooking
from customers.linking import issue_link_code
from inventory.models import InventoryItem
from job_cards.models import JobCard
from notifications.models import Notification
from vehicles.models import PersonalVehicle
from workshops.models import Technician, Workshop, WorkshopService
from workshops.operating_hours import WEEKDAYS, WORKSHOP_TIME_ZONE, save_weekly_operating_hours

from .models import Quotation
from .tests import QuotationFixture


class CustomerAuthorizationJourneyTests(TestCase):
    def test_registration_to_revised_approval_paid_invoice_and_reports(self):
        owner = User.objects.create_user(username='approval-journey-owner', role=User.Role.WORKSHOP_ADMIN)
        shop = Workshop.objects.create(owner=owner, name='Fictional Authorization Garage', is_discoverable=True,
                                       latitude=Decimal('23.76'), longitude=Decimal('90.40'))
        service = WorkshopService.objects.create(workshop=shop, name='Fictional brake check', category='brakes',
                                                 pricing_type='fixed', base_price=Decimal('875.50'), duration_minutes=30)
        save_weekly_operating_hours(shop, {day: {'is_closed': False, 'opens_at': time(9), 'closes_at': time(18)} for day in WEEKDAYS})
        item = InventoryItem.objects.create(workshop=shop, part_name='Brake pad', part_number='AUTH-PAD', quantity=10,
                                            unit_price=Decimal('29.99'), billing_unit_price=Decimal('100.00'))
        tech = Technician.objects.create(workshop=shop, full_name='Fictional Technician', phone='0000000011', specialization='general')
        password = 'Fictional-Customer-Password!4312'
        self.assertEqual(self.client.post(reverse('accounts:register'), {
            'username': 'fictional-quote-journey', 'first_name': 'Fictional', 'last_name': 'Example', 'email': 'journey@example.com',
            'password1': password, 'password2': password,
        }).status_code, 302)
        customer = User.objects.get(username='fictional-quote-journey')
        self.assertRedirects(self.client.post(reverse('accounts:login'), {
            'username': customer.username, 'password': password, 'account_type': 'customer',
        }), reverse('customer_portal:dashboard'))
        self.assertEqual(self.client.post(reverse('customer_portal:garage_add'), {
            'registration_number': 'AUTH-101', 'make': 'Honda', 'model': 'Fit', 'year': 2022, 'color': 'Blue',
        }).status_code, 302)
        car = PersonalVehicle.objects.get(owner=customer)
        self.assertContains(self.client.get(reverse('customer_portal:workshop_discovery'), {'q': shop.name}), shop.name)
        day = timezone.localdate(timezone=WORKSHOP_TIME_ZONE) + timedelta(days=2)
        self.assertEqual(self.client.post(reverse('customer_portal:book_workshop', args=[shop.pk]), {
            'service': service.pk, 'personal_vehicle': car.pk, 'contact_name': 'Fictional Example',
            'contact_phone': '0000000012', 'contact_email': customer.email, 'appointment_date': day.isoformat(),
            'appointment_time': '09:00', 'complaint': 'Fictional brake complaint', 'submission_token': uuid4(),
        }).status_code, 302)
        booking = ServiceBooking.objects.get(customer=customer)
        self.assertTrue(Notification.objects.filter(recipient=owner, event_key=f'booking:{booking.pk}:requested').exists())
        staff = Client()
        staff.force_login(owner)
        self.assertEqual(staff.post(reverse('workshops:booking_accept', args=[booking.pk]), {'confirmed': 'on'}).status_code, 302)
        self.assertTrue(Notification.objects.filter(recipient=customer, event_key=f'booking:{booking.pk}:accepted').exists())
        self.assertEqual(staff.post(reverse('workshops:booking_convert', args=[booking.pk]), {
            'confirmed': 'on', 'customer': 'new', 'vehicle': 'new',
        }).status_code, 302)
        booking.refresh_from_db()
        job = booking.job_card
        self.assertEqual((job.customer.account_id, job.vehicle.registration_number, booking.base_price),
                         (customer.pk, car.registration_number, Decimal('875.50')))
        self.assertTrue(Notification.objects.filter(recipient=customer, event_key=f'booking:{booking.pk}:converted').exists())
        self.assertEqual(staff.post(reverse('job_cards:edit', args=[job.pk]), {
            'status': JobCard.Status.PENDING, 'complaint': job.complaint, 'diagnosis': 'Internal inspection findings',
            'technician': tech.pk,
        }).status_code, 302)
        job.refresh_from_db()
        self.assertEqual(job.technician_id, tech.pk)
        status_url = reverse('job_cards:status', args=[job.pk])
        self.assertEqual(staff.post(status_url, {'status': JobCard.Status.DIAGNOSING}).status_code, 302)
        self.assertEqual(staff.post(reverse('quotations:create', args=[job.pk])).status_code, 302)

        def edit_quote(quote, value):
            url = reverse('quotations:edit', args=[quote.pk])
            form = staff.get(url).context['form']
            response = staff.post(url, {
                'token': form.initial['token'], 'validity_days': 10, 'discount': '50.00', 'remarks': 'Review the proposed repair',
                'form-TOTAL_FORMS': 2, 'form-INITIAL_FORMS': quote.lines.count(),
                'form-0-kind': 'labour', 'form-0-description': 'Brake labour', 'form-0-quantity': 1, 'form-0-unit_price': value,
                'form-1-kind': 'part', 'form-1-item_id': item.pk, 'form-1-description': 'Brake pad', 'form-1-quantity': 2,
            })
            self.assertEqual(response.status_code, 302)
            quote.refresh_from_db()

        def action(client, quote, name, **extras):
            url = reverse('quotations:action', args=[quote.pk, name])
            values = client.get(url).context['form'].initial
            response = client.post(url, {'confirmed': 'on', **values, **extras})
            self.assertEqual(response.status_code, 302, (name, response.context and response.context['form'].errors))
            quote.refresh_from_db()

        first = job.quotations.get()
        directory = staff.get(reverse('quotations:list'), {'q': job.reference}).context['page_obj']
        self.assertEqual(list(directory.object_list), [first])
        invalid_filters = staff.get(reverse('quotations:list'), {'start': '0001-01-01'}).context
        self.assertIn('supported calendar', str(invalid_filters['form'].errors))
        self.assertEqual(invalid_filters['page_obj'].paginator.count, 0)
        edit_quote(first, '450.00')
        action(staff, first, 'send')
        self.assertEqual(InventoryItem.objects.get(pk=item.pk).quantity, 10)
        self.assertTrue(Notification.objects.filter(recipient=customer, event_key=f'quotation:{first.pk}:sent').exists())
        self.assertContains(self.client.get(reverse('quotations:detail', args=[first.pk])), '600.00')
        self.assertEqual(staff.post(status_url, {'status': JobCard.Status.IN_PROGRESS}).status_code, 400)
        action(self.client, first, 'reject', reason='Please adjust labour.')
        self.assertTrue(Notification.objects.filter(recipient=owner, event_key=f'quotation:{first.pk}:rejected').exists())
        action(staff, first, 'revise')
        second = job.quotations.get(revision=2)
        edit_quote(second, '400.00')
        action(staff, second, 'send')
        self.assertTrue(Notification.objects.filter(recipient=customer, event_key=f'quotation:{second.pk}:revised').exists())
        first.refresh_from_db()
        self.assertEqual((first.status, first.decision), ('superseded', 'rejected'))
        action(self.client, second, 'approve')
        self.assertTrue(Notification.objects.filter(recipient=owner, event_key=f'quotation:{second.pk}:approved').exists())
        self.assertEqual(InventoryItem.objects.get(pk=item.pk).quantity, 10)
        self.assertEqual(staff.post(status_url, {'status': JobCard.Status.IN_PROGRESS}).status_code, 302)
        self.assertEqual(staff.post(reverse('job_cards:parts', args=[job.pk]), {
            'item_id': item.pk, 'quantity': 1, 'revision': 0, 'token': uuid4(),
        }).status_code, 302)
        self.assertEqual(InventoryItem.objects.get(pk=item.pk).quantity, 9)
        self.assertEqual(staff.post(reverse('job_cards:progress', args=[job.pk]), {
            'message': 'The replacement brake pad was fitted.', 'token': uuid4(),
        }).status_code, 302)
        self.assertTrue(Notification.objects.filter(recipient=customer, target_id=job.pk, message__contains='posted a repair update').exists())
        self.assertEqual(staff.post(status_url, {'status': JobCard.Status.COMPLETED}).status_code, 302)
        action(staff, second, 'convert')
        invoice = Invoice.objects.get(job=job)
        self.assertEqual((invoice.subtotal, invoice.grand_total, invoice.quotation_id), (Decimal('500'), Decimal('450'), second.pk))
        self.assertEqual(invoice.lines.count(), 1)
        invoice_context = staff.get(reverse('billing:detail', args=[invoice.pk])).context
        preview = invoice_context['preview']
        self.assertEqual((preview['total'], len(preview['lines'])), (Decimal('450'), 2))
        difference = invoice_context['quotation_differences'][0]
        self.assertEqual((difference['description'], difference['approved_quantity'], difference['billed_quantity']),
                         ('Brake pad', 2, 1))
        self.assertEqual(invoice_context['quotation_overages'], [])
        self.assertEqual(staff.post(reverse('billing:issue', args=[invoice.pk]), {'revision': preview['revision']}).status_code, 302)
        invoice.refresh_from_db()
        self.assertTrue(Notification.objects.filter(recipient=customer, event_key=f'invoice:{invoice.pk}:issued').exists())
        for amount, balance in [('150.00', '300.00'), ('300.00', '0.00')]:
            self.assertEqual(staff.post(reverse('billing:payment', args=[invoice.pk]), {
                'method': 'cash', 'amount': amount, 'token': uuid4(),
            }).status_code, 302)
            self.assertEqual(invoice.outstanding, Decimal(balance))
        self.assertEqual(invoice.payment_status, Invoice.PaymentStatus.PAID)
        self.assertTrue(Notification.objects.filter(recipient=customer, target_id=invoice.pk, message__contains='fully paid').exists())
        self.assertContains(self.client.get(reverse('quotations:detail', args=[second.pk])), 'View issued invoice')
        self.assertContains(self.client.get(reverse('customer_portal:invoice_detail', args=[invoice.pk])), 'Paid')
        portal = self.client.get(reverse('customer_portal:dashboard'))
        self.assertEqual(portal.context['history_page'].paginator.count, 1)
        summary = dict(staff.get(reverse('reports:overview')).context['summary'])
        self.assertEqual((summary['Invoiced in period (BDT)'], summary['Collected in period (BDT)'], summary['Current outstanding (BDT)']),
                         (Decimal('450'), Decimal('450'), Decimal('0')))


class WalkInHistoryTests(QuotationFixture):
    def test_walk_in_history_becomes_available_only_after_the_verified_account_link(self):
        self.workshop_customer.account = None
        self.workshop_customer.save(update_fields=['account'])
        quote = self.send(self.draft())
        decision = self.decide(quote, actor=self.owner, source='in_person')
        self.job.status = JobCard.Status.COMPLETED
        self.job.save(update_fields=['status'])
        draft, _ = self.convert(decision)
        invoice, _ = issue_invoice(self.owner, self.job.pk, revision=invoice_preview(draft)['revision'])
        record_payment(self.owner, self.job.pk, amount=Decimal('350'), method='cash', transaction_reference='', token=uuid4())
        invoice_url = reverse('customer_portal:invoice_detail', args=[invoice.pk])
        quote_url = reverse('quotations:detail', args=[decision.pk])
        self.client.force_login(self.customer)
        for url in (invoice_url, quote_url):
            self.assertEqual(self.client.get(url).status_code, 404)

        code, _ = issue_link_code(self.owner, self.workshop_customer.pk)
        preview_url = reverse('customer_portal:confirm_link')
        self.assertRedirects(self.client.post(reverse('customer_portal:link'), {'code': code}), preview_url)
        token = self.client.get(preview_url).context['form'].initial['confirmation']
        self.assertRedirects(self.client.post(preview_url, {'confirmation': token}), reverse('customer_portal:dashboard'))
        self.assertContains(self.client.get(quote_url), 'Offline · in person')
        self.assertContains(self.client.get(invoice_url), 'Paid')
        self.assertContains(self.client.get(reverse('customer_portal:dashboard')), self.job.reference)
        self.client.force_login(self.other)
        for url in (invoice_url, quote_url):
            self.assertEqual(self.client.get(url).status_code, 404)
