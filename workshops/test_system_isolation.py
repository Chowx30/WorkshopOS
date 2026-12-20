from decimal import Decimal
from uuid import uuid4

from django.urls import reverse

from assistant.tools import execute_tool
from billing.services import create_invoice, invoice_preview, issue_invoice, save_invoice_draft
from customers.models import WorkshopCustomer
from inventory.models import InventoryItem
from job_cards.models import JobCard
from job_cards.operations import add_customer_progress
from notifications.models import Notification
from quotations.tests import QuotationFixture
from vehicles.models import PersonalVehicle, Vehicle
from workshops.models import Technician


class SystemIsolationTests(QuotationFixture):
    def setUp(self):
        self.other_workshop.is_active = False
        self.other_workshop.save(update_fields=['is_active'])
        self.duplicate = WorkshopCustomer.objects.create(
            workshop=self.other_workshop, account=self.customer, full_name=self.workshop_customer.full_name,
            phone='0000000077', notes='Second workshop private note',
        )
        self.foreign_car = Vehicle.objects.create(
            workshop=self.other_workshop, customer=self.duplicate, registration_number=self.vehicle.registration_number,
            make='Fictional other', model='City',
        )
        self.foreign_job = JobCard.objects.create(
            workshop=self.other_workshop, customer=self.duplicate, vehicle=self.foreign_car, complaint='Second workshop inspection',
        )
        self.foreign_item = InventoryItem.objects.create(
            workshop=self.other_workshop, part_number=self.item.part_number, part_name='Second workshop pads', quantity=3,
            billing_unit_price=Decimal('10.00'),
        )
        self.foreign_tech = Technician.objects.create(
            workshop=self.other_workshop, full_name='Second workshop technician', specialization='engine',
            phone='0000000066', is_active=False,
        )
        self.personal = PersonalVehicle.objects.create(owner=self.other, registration_number='FIC-GARAGE', make='Toyota', model='Yaris')
        self.foreign_invoice, _ = create_invoice(self.outsider, self.foreign_job.pk)
        draft = save_invoice_draft(
            self.outsider, self.foreign_job.pk, charges=[{
                'kind': 'labour', 'description': 'Second workshop labour', 'quantity': 1, 'unit_price': Decimal('37.25'),
            }], discount=Decimal('0'), revision=invoice_preview(self.foreign_invoice)['revision'],
        )
        self.foreign_invoice, _ = issue_invoice(self.outsider, self.foreign_job.pk, revision=invoice_preview(draft)['revision'])
        add_customer_progress(self.outsider, self.foreign_job.pk, message='Second workshop visible update', token=uuid4())

    def test_owner_directory_search_print_export_and_mutations_stay_in_their_workshop(self):
        self.client.force_login(self.owner)
        for name, pk in (
            ('customers:detail', self.duplicate.pk), ('vehicles:detail', self.foreign_car.pk),
            ('job_cards:detail', self.foreign_job.pk), ('inventory:edit', self.foreign_item.pk),
            ('workshops:technician_detail', self.foreign_tech.pk), ('billing:detail', self.foreign_invoice.pk),
            ('billing:print', self.foreign_invoice.pk),
        ):
            with self.subTest(route=name):
                self.assertEqual(self.client.get(reverse(name, args=[pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse('billing:payment', args=[self.foreign_invoice.pk]), {
            'amount': '30', 'method': 'cash', 'token': uuid4(),
        }).status_code, 404)
        self.assertFalse(self.foreign_invoice.payments.exists())
        self.assertNotContains(self.client.get(reverse('inventory:export'), {'q': self.item.part_number}), 'Second workshop pads')
        self.assertNotContains(self.client.get(reverse('reports:csv', args=['finance'])), '37.25')
        response = self.client.get(reverse('customers:list'), {'q': self.duplicate.full_name})
        self.assertEqual(response.context['page_obj'].paginator.count, 1)
        self.assertEqual(execute_tool(self.owner, 'get_inventory_item', {'item_id': self.foreign_item.pk})['code'], 'not_found')
        self.assertEqual(execute_tool(self.owner, 'get_invoice_details', {'invoice_id': self.foreign_invoice.pk})['code'], 'not_found')

    def test_customer_can_see_both_linked_workshops_and_no_other_customer_data(self):
        quote = self.decide(self.send(self.draft()))
        self.client.force_login(self.customer)
        self.assertContains(self.client.get(reverse('customer_portal:repair_detail', args=[self.foreign_job.pk])),
                            'Second workshop visible update')
        self.assertContains(self.client.get(reverse('customer_portal:invoice_print', args=[self.foreign_invoice.pk])), '37.25')
        self.assertEqual(self.client.get(reverse('customer_portal:garage_detail', args=[self.personal.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse('reports:overview')).status_code, 403)
        self.assertEqual(self.client.get(reverse('quotations:print', args=[quote.pk])).status_code, 200)
        notice = Notification.objects.filter(recipient=self.customer, workshop=self.other_workshop, target='job').get()
        self.assertEqual(self.client.get(reverse('notifications:open', args=[notice.pk])).status_code, 302)
        self.client.force_login(self.other)
        for name, pk in (
            ('customer_portal:repair_detail', self.foreign_job.pk), ('customer_portal:invoice_print', self.foreign_invoice.pk),
            ('quotations:print', quote.pk), ('notifications:open', notice.pk),
        ):
            with self.subTest(route=name):
                self.assertEqual(self.client.get(reverse(name, args=[pk])).status_code, 404)
