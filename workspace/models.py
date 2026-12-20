from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models


class AccountPreferences(models.Model):
    class Mode(models.TextChoices):
        TEXT = 'text', 'Text'
        VOICE = 'voice', 'Voice'

    account = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='workspace_preferences')
    booking_updates = models.BooleanField(default=True)
    quotation_updates = models.BooleanField(default=True)
    repair_updates = models.BooleanField(default=True)
    billing_updates = models.BooleanField(default=True)
    inventory_alerts = models.BooleanField(default=True)
    spoken_replies = models.BooleanField(null=True, default=None)
    assistant_mode = models.CharField(max_length=8, choices=Mode.choices, default=Mode.TEXT)


class DocumentDefaults(models.Model):
    workshop = models.OneToOneField('workshops.Workshop', on_delete=models.PROTECT, related_name='document_defaults')
    quotation_validity_days = models.PositiveSmallIntegerField(default=14, validators=[MinValueValidator(1), MaxValueValidator(365)])
    quotation_terms = models.TextField(blank=True, max_length=2000)
    invoice_footer = models.TextField(blank=True, max_length=2000)
    payment_instructions = models.TextField(blank=True, max_length=2000)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(quotation_validity_days__range=(1, 365)), name='document_validity_range')]


def document_defaults(workshop):
    try:
        return workshop.document_defaults
    except DocumentDefaults.DoesNotExist:
        return DocumentDefaults(workshop=workshop)
