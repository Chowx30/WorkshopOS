from django.conf import settings
from django.db import models


class Notification(models.Model):
    class Category(models.TextChoices):
        BOOKING = 'booking_updates', 'Bookings'
        QUOTATION = 'quotation_updates', 'Quotations'
        REPAIR = 'repair_updates', 'Repairs'
        BILLING = 'billing_updates', 'Billing'
        INVENTORY = 'inventory_alerts', 'Inventory'

    class Target(models.TextChoices):
        BOOKING = 'booking', 'Booking'
        QUOTATION = 'quotation', 'Quotation'
        JOB = 'job', 'Job Card'
        INVOICE = 'invoice', 'Invoice'
        INVENTORY = 'inventory', 'Inventory'

    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='notifications')
    workshop = models.ForeignKey('workshops.Workshop', on_delete=models.CASCADE)
    category = models.CharField(max_length=24, choices=Category.choices)
    message = models.CharField(max_length=160)
    target = models.CharField(max_length=12, choices=Target.choices)
    target_id = models.PositiveBigIntegerField()
    event_key = models.CharField(max_length=128)
    created_at = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at', '-pk']
        indexes = [models.Index(fields=['recipient', 'read_at', '-created_at'], name='notice_recipient_read_idx')]
        constraints = [models.UniqueConstraint(fields=['recipient', 'event_key'], name='notice_unique_event_recipient')]
