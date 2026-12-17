from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db import models

from config.model_validation import RelationshipValidationMixin, validate_related_user_role


class WorkshopCustomer(RelationshipValidationMixin, models.Model):
    class ContactMethod(models.TextChoices):
        PHONE = 'phone', 'Phone call'
        SMS = 'sms', 'SMS'
        WHATSAPP = 'whatsapp', 'WhatsApp'
        EMAIL = 'email', 'Email'

    relationship_fields = ('workshop_id', 'account_id')

    # Protect customer records from accidental deletion of their workshop.
    workshop = models.ForeignKey('workshops.Workshop', on_delete=models.PROTECT, related_name='customers')
    full_name = models.CharField(
        max_length=255,
        validators=[RegexValidator(r'\S', 'Enter a customer name, not only whitespace.')],
    )
    # Allow common phone formatting without assuming a country or unique number.
    phone = models.CharField(max_length=32, validators=[RegexValidator(
        r'^\+?(?:[ ().-]*[0-9]){7,15}[ ().-]*$',
        'Enter a phone number with 7–15 digits; spaces, parentheses, dots and dashes are allowed.',
    )])
    email = models.EmailField(blank=True)
    address = models.TextField(blank=True)
    city = models.CharField(max_length=100, blank=True)
    preferred_contact_method = models.CharField(max_length=20, choices=ContactMethod.choices, blank=True)
    notes = models.TextField(blank=True)
    # Reserve an optional login link; deleting that login must preserve the customer record.
    account = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='workshop_customer_records', limit_choices_to={'role': 'customer'},
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['full_name', 'pk']
        # Keep workshop-specific lists ordered efficiently without merging duplicates.
        indexes = [models.Index(fields=['workshop', 'full_name'], name='customer_workshop_name_idx')]
        constraints = [
            models.CheckConstraint(condition=~models.Q(full_name=''), name='customer_name_not_empty'),
            models.CheckConstraint(condition=~models.Q(phone=''), name='customer_phone_not_empty'),
        ]

    def clean(self):
        super().clean()
        # Email can be optional unless the customer chooses it as their contact method.
        if self.preferred_contact_method == self.ContactMethod.EMAIL and not self.email:
            raise ValidationError({'email': 'Add an email address to use email as the preferred contact method.'})

    def validate_relationship_change(self, current, updated, using):
        if current is None or current['account_id'] != updated['account_id']:
            validate_related_user_role(
                updated.get('account_id'), 'customer', 'account', 'Select a Customer account.', using,
            )
        if current is not None and current['workshop_id'] != updated['workshop_id']:
            workshop_id = updated['workshop_id']
            if (self.vehicles.using(using).exclude(workshop_id=workshop_id).exists()
                    or self.job_cards.using(using).exclude(workshop_id=workshop_id).exists()):
                raise ValidationError({'workshop': "The new workshop must match this customer's vehicles and job cards."})

    def __str__(self):
        return self.full_name


class WorkshopCustomerLinkCode(models.Model):
    customer = models.OneToOneField(WorkshopCustomer, on_delete=models.CASCADE, related_name='link_code')
    # Keep the workshop that authorized issuance even if the customer record moves later.
    workshop = models.ForeignKey('workshops.Workshop', on_delete=models.CASCADE)
    digest = models.CharField(max_length=64, unique=True, editable=False)
    issued_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(expires_at__gt=models.F('issued_at')), name='link_code_valid_expiry'),
            models.CheckConstraint(
                condition=models.Q(consumed_at__isnull=True) | models.Q(revoked_at__isnull=True),
                name='link_code_one_terminal_state',
            ),
        ]


class AccountLinkQuota(models.Model):
    account = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, primary_key=True)
    window = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
