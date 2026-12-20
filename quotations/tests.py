from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from billing.models import Invoice
from billing.services import invoice_preview, issue_invoice, save_invoice_draft
from customers.models import WorkshopCustomer
from inventory.models import InventoryItem
from job_cards.models import JobCard
from job_cards.operations import set_job_part_quantity
from notifications.models import Notification
from vehicles.models import Vehicle
from workshops.models import Workshop

from .models import Quotation
from .services import convert_quote, create_quote, decide_quote, expire_quote, preview_quote, save_draft, send_quote, withdraw_quote


class QuotationFixture(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username='quotation-owner', role=User.Role.WORKSHOP_ADMIN)
        cls.outsider = User.objects.create_user(username='quotation-outsider', role=User.Role.WORKSHOP_ADMIN)
        cls.customer = User.objects.create_user(username='quotation-customer')
        cls.other = User.objects.create_user(username='quotation-other')
        cls.workshop = Workshop.objects.create(name='Fictional Repair Shop', owner=cls.owner)
        cls.other_workshop = Workshop.objects.create(name='Separate Workshop', owner=cls.outsider)
        cls.workshop_customer = WorkshopCustomer.objects.create(workshop=cls.workshop, account=cls.customer, full_name='Fictional Customer', phone='0000000044')
        cls.vehicle = Vehicle.objects.create(workshop=cls.workshop, customer=cls.workshop_customer, make='Honda', model='Fit', registration_number='QT-FIC')
        cls.job = JobCard.objects.create(workshop=cls.workshop, customer=cls.workshop_customer, vehicle=cls.vehicle, complaint='Inspect fictional brakes')
        cls.item = InventoryItem.objects.create(workshop=cls.workshop, part_name='Fictional pad', part_number='PAD', quantity=10,
                                                unit_price=Decimal('29.99'), billing_unit_price=Decimal('100.00'))
        cls.other_item = InventoryItem.objects.create(workshop=cls.other_workshop, part_name='Separate part', part_number='OTHER', quantity=10)

    def token(self, quote):
        return preview_quote(quote)['revision_token']

    def draft(self, previous=None, *, labour='400.00', qty=2, discount='50.00'):
        quote, _ = create_quote(self.owner, self.job.pk, previous_id=previous.pk if previous else None,
                                token=self.token(previous) if previous else None)
        return save_draft(
            self.owner, self.job.pk, quote.pk, token=self.token(quote), validity_days=14,
            remarks='Fictional repair estimate', terms='Valid on approval',
            discount=Decimal(discount), charges=[
                {'kind': 'labour', 'description': 'Brake labour', 'quantity': 1, 'unit_price': Decimal(labour)},
                {'kind': 'part', 'item_id': self.item.pk, 'quantity': qty, 'unit_price': None},
            ],
        )

    def send(self, quote):
        return send_quote(self.owner, self.job.pk, quote.pk, token=self.token(quote))

    def decide(self, quote, *, actor=None, source='portal', decision='approved'):
        return decide_quote(actor or self.customer, self.job.pk, quote.pk, token=self.token(quote),
                            source=source, decision=decision, reason='Fictional rejection reason' if decision == 'rejected' else '')

    def convert(self, quote, invoice=None):
        return convert_quote(self.owner, self.job.pk, quote.pk, token=self.token(quote),
                             invoice_token=invoice_preview(invoice)['revision'] if invoice else '')


class QuotationServiceTests(QuotationFixture):
    def test_review_revision_and_approval_do_not_move_stock(self):
        first = self.draft()
        self.assertEqual((first.subtotal, first.discount, first.total), (Decimal('600'), Decimal('50'), Decimal('550')))
        quote = self.send(first)
        before = quote.document
        self.assertEqual(quote.recipient_id, self.customer.pk)
        self.assertTrue(Notification.objects.filter(recipient=self.customer, event_key=f'quotation:{quote.pk}:sent').exists())
        self.job.status = JobCard.Status.IN_PROGRESS
        with self.assertRaisesMessage(ValidationError, 'Obtain approval'):
            self.job.save(update_fields=['status'])
        self.job.status = JobCard.Status.DIAGNOSING
        self.job.save(update_fields=['status'])
        with self.assertRaisesMessage(ValidationError, 'Obtain approval'):
            set_job_part_quantity(self.owner, self.job.pk, item_id=self.item.pk, quantity=1, revision=0, token=uuid4())
        rejected = self.decide(quote, decision='rejected')
        self.assertTrue(Notification.objects.filter(recipient=self.owner, event_key=f'quotation:{quote.pk}:rejected').exists())
        second = self.draft(rejected, labour='375.00')
        self.assertEqual(Quotation.objects.get(pk=quote.pk).decision, 'rejected')
        revised = self.send(second)
        old = Quotation.objects.get(pk=quote.pk)
        self.assertEqual((old.status, old.decision, old.document), ('superseded', 'rejected', before))
        for actor in (self.other, self.outsider, self.owner):
            with self.assertRaises(ValidationError):
                self.decide(revised, actor=actor)
        approved = self.decide(revised)
        self.assertEqual((approved.decision, approved.decision_source, approved.decided_by), ('approved', 'portal', self.customer))
        for outdated in (old, approved):
            with self.assertRaises(ValidationError):
                self.decide(outdated)
        self.assertEqual(InventoryItem.objects.get(pk=self.item.pk).quantity, 10)
        self.assertFalse(Invoice.objects.exists())
        self.assertFalse(self.job.part_usages.exists())

    def test_discount_line_validation_and_expired_withdrawn_quotes(self):
        draft = create_quote(self.owner, self.job.pk)[0]
        terms = {'remarks': '', 'terms': '', 'validity_days': 5, 'token': self.token(draft)}
        with self.assertRaisesMessage(ValidationError, 'Select an item'):
            save_draft(self.owner, self.job.pk, draft.pk, discount=Decimal('0'), **terms, charges=[
                {'kind': 'part', 'description': 'Separate part', 'quantity': 1, 'unit_price': Decimal('10'), 'item_id': self.other_item.pk},
            ])
        with self.assertRaises(ValidationError):
            save_draft(self.owner, self.job.pk, draft.pk, discount=Decimal('10'), **terms, charges=[])
        self.assertFalse(draft.lines.exists())
        sent = self.send(self.draft())
        now = timezone.now() + timedelta(days=15)
        self.assertTrue(expire_quote(self.job.pk, sent.pk, now))
        self.assertFalse(expire_quote(self.job.pk, sent.pk, now))
        sent.refresh_from_db()
        self.assertEqual(sent.status, 'expired')
        self.assertEqual(Notification.objects.filter(recipient=self.owner, event_key=f'quotation:{sent.pk}:expired').count(), 1)
        self.assertRaises(ValidationError, self.decide, sent)
        revision = self.send(self.draft(sent))
        withdrawn = withdraw_quote(self.owner, self.job.pk, revision.pk, token=self.token(revision))
        self.assertRaises(ValidationError, self.decide, withdrawn)

    def test_offline_decision_and_reapproval_after_increased_invoice_scope(self):
        with self.assertRaises(ValidationError):
            self.decide(self.send(self.draft()), actor=self.owner, source='phone')
        self.workshop_customer.account = None
        self.workshop_customer.save(update_fields=['account'])
        first = self.job.quotations.get()
        walk_in = self.send(self.draft(first))
        approved = self.decide(walk_in, actor=self.owner, source='written')
        self.assertEqual((approved.decided_by, approved.decision_source), (self.owner, 'written'))
        set_job_part_quantity(self.owner, self.job.pk, item_id=self.item.pk, quantity=1, revision=0, token=uuid4())
        invoice, created = self.convert(approved)
        self.assertTrue(created)
        self.assertFalse(self.convert(approved, invoice)[1])
        self.assertEqual(invoice.lines.count(), 1)
        self.assertEqual(invoice_preview(invoice)['total'], Decimal('450'))
        revised_invoice = save_invoice_draft(self.owner, self.job.pk, revision=invoice_preview(invoice)['revision'],
                                            discount=Decimal('50'), charges=[
            {'kind': 'labour', 'description': 'Brake labour', 'quantity': 1, 'unit_price': Decimal('425')},
        ])
        with self.assertRaisesMessage(ValidationError, 'revised quotation'):
            issue_invoice(self.owner, self.job.pk, revision=invoice_preview(revised_invoice)['revision'])
        self.assertFalse(Invoice.objects.get(pk=invoice.pk).is_issued)
        latest = self.decide(self.send(self.draft(approved, labour='425.00')), actor=self.owner, source='phone')
        invoice, _ = self.convert(latest, revised_invoice)
        self.assertEqual(invoice.lines.count(), 1)
        issued, _ = issue_invoice(self.owner, self.job.pk, revision=invoice_preview(invoice)['revision'])
        self.assertEqual((issued.grand_total, issued.quotation_id), (Decimal('475'), latest.pk))
        self.assertEqual(issued.lines.filter(kind='part').count(), 1)

    def test_web_isolation_and_explicit_customer_confirmation(self):
        quote = self.send(self.draft())
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.customer)
        url = reverse('quotations:action', args=[quote.pk, 'approve'])
        page = client.get(url)
        self.assertContains(page, 'Confirm approve quotation')
        data = {'token': page.context['form'].initial['token']}
        self.assertEqual(client.post(url, data).status_code, 403)
        data['csrfmiddlewaretoken'] = client.cookies['csrftoken'].value
        self.assertEqual(client.post(url, data).status_code, 400)
        self.assertEqual(Quotation.objects.get(pk=quote.pk).status, 'sent')
        self.assertEqual(client.post(url, {**data, 'confirmed': 'on'}).status_code, 302)
        self.assertContains(client.get(reverse('quotations:print', args=[quote.pk])), '550.00')
        for user in (self.other, self.outsider):
            client.force_login(user)
            self.assertEqual(client.get(reverse('quotations:detail', args=[quote.pk])).status_code, 404)
