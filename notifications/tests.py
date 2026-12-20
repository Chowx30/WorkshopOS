from datetime import timedelta
from io import StringIO
from uuid import uuid4

from django.core.management import call_command
from django.db import transaction
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from job_cards.operations import add_customer_progress
from quotations.tests import QuotationFixture
from workspace.models import AccountPreferences

from .models import Notification
from .services import Category, Target, notify


class NotificationTests(QuotationFixture):
    def test_stock_alerts_enter_states_once_and_preferences_apply(self):
        self.item.reorder_level = 3
        self.item.save(update_fields=['reorder_level'])
        for quantity in (3, 2, 2, 0, 0, 8, 1):
            self.item.quantity = quantity
            self.item.save(update_fields=['quantity'])
        rows = Notification.objects.filter(recipient=self.owner, category=Category.INVENTORY).order_by('pk')
        self.assertEqual(list(rows.values_list('message', flat=True)), [
            'An inventory item is low in stock.', 'An inventory item is out of stock.', 'An inventory item is low in stock.',
        ])
        AccountPreferences.objects.create(account=self.owner, inventory_alerts=False)
        self.item.quantity = 0
        self.item.save(update_fields=['quantity'])
        self.assertEqual(rows.count(), 3)

    def test_event_and_recipient_preferences_are_atomic_and_idempotent(self):
        token = uuid4()
        try:
            with transaction.atomic():
                add_customer_progress(self.owner, self.job.pk, message='Rolled back', token=token)
                raise RuntimeError('force rollback')
        except RuntimeError:
            pass
        self.assertFalse(Notification.objects.exists())
        for _ in range(2):
            add_customer_progress(self.owner, self.job.pk, message='Updated', token=token)
        notice = Notification.objects.get()
        self.assertEqual((notice.recipient_id, notice.target_id), (self.customer.pk, self.job.pk))
        self.assertNotIn('Updated', notice.message)
        AccountPreferences.objects.create(account=self.customer, repair_updates=False)
        add_customer_progress(self.owner, self.job.pk, message='Another progress update', token=uuid4())
        self.assertEqual(Notification.objects.count(), 1)

    def test_read_state_csrf_ownership_target_and_filters(self):
        add_customer_progress(self.owner, self.job.pk, message='Repair update', token=uuid4())
        notice = Notification.objects.get()
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.customer)
        self.assertContains(client.get(reverse('notifications:list'), {'state': 'unread'}), notice.message)
        self.assertRedirects(client.get(reverse('notifications:open', args=[notice.pk])),
                             reverse('customer_portal:repair_detail', args=[self.job.pk]), fetch_redirect_response=False)
        self.assertIsNone(Notification.objects.get(pk=notice.pk).read_at)
        url = reverse('notifications:read', args=[notice.pk])
        self.assertEqual(client.get(url).status_code, 405)
        self.assertEqual(client.post(url).status_code, 403)
        self.assertEqual(client.post(url, {'csrfmiddlewaretoken': client.cookies['csrftoken'].value}).status_code, 302)
        self.assertIsNotNone(Notification.objects.get(pk=notice.pk).read_at)
        self.assertEqual(client.get(reverse('notifications:list'), {'state': 'unread'}).context['page_obj'].paginator.count, 0)
        client.force_login(self.other)
        self.assertEqual(client.get(reverse('notifications:open', args=[notice.pk])).status_code, 404)
        notify(recipient_id=self.other.pk, workshop_id=self.workshop.pk, category=Category.REPAIR, target=Target.JOB,
               target_id=self.job.pk, event_key='fictional:bad-target', message='Generic repair update')
        forged = Notification.objects.get(recipient=self.other)
        self.assertEqual(client.get(reverse('notifications:open', args=[forged.pk])).status_code, 404)
        client.force_login(self.customer)
        Notification.objects.filter(pk=notice.pk).update(workshop=self.other_workshop)
        self.assertEqual(client.get(reverse('notifications:open', args=[notice.pk])).status_code, 404)

    def test_scheduled_alerts_are_repeatable(self):
        quote = self.send(self.draft())
        Quotation = type(quote)
        now = timezone.now()
        Quotation.objects.filter(pk=quote.pk).update(sent_at=now - timedelta(days=2), expires_at=now - timedelta(days=1))
        type(self.job).objects.filter(pk=self.job.pk).update(estimated_completion=now - timedelta(hours=1))
        for _ in range(2):
            call_command('check_operational_alerts', stdout=StringIO())
        quote.refresh_from_db()
        self.assertEqual(quote.status, 'expired')
        self.assertEqual(Notification.objects.filter(recipient=self.owner).count(), 2)
        type(self.job).objects.filter(pk=self.job.pk).update(estimated_completion=now - timedelta(hours=2))
        for _ in range(2):
            call_command('check_operational_alerts', stdout=StringIO())
        self.assertEqual(Notification.objects.filter(recipient=self.owner).count(), 3)
        AccountPreferences.objects.create(account=self.owner, repair_updates=False)
        type(self.job).objects.filter(pk=self.job.pk).update(estimated_completion=now - timedelta(hours=3))
        call_command('check_operational_alerts', stdout=StringIO())
        self.assertEqual(Notification.objects.filter(recipient=self.owner).count(), 3)
