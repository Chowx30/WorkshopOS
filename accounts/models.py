from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.db import models, router

from config.model_validation import RelationshipValidationMixin


# Preserve Django's authentication fields, user manager, and password hashing.
class User(RelationshipValidationMixin, AbstractUser):
    # Business roles do not grant staff or superuser privileges.
    class Role(models.TextChoices):
        CUSTOMER = 'customer', 'Customer'
        WORKSHOP_ADMIN = 'workshop_admin', 'Workshop Admin'
        SERVICE_ADVISOR = 'service_advisor', 'Service Advisor'
        TECHNICIAN = 'technician', 'Technician'
        INVENTORY_BILLING = 'inventory_billing', 'Inventory & Billing'

    # Future public registration must use this default and ignore submitted roles.
    role = models.CharField(
        max_length=20,
        choices=Role.choices,
        default=Role.CUSTOMER,
    )
    relationship_fields = ('role',)

    def clean(self):
        super().clean()
        if self.pk is not None:
            self.validate_linked_role(self.role, router.db_for_read(type(self), instance=self))

    def validate_relationship_change(self, current, updated, using):
        if current is not None:
            self.validate_linked_role(updated['role'], using)

    def validate_linked_role(self, role, using):
        from workshops.models import Workshop

        if role != self.Role.WORKSHOP_ADMIN and Workshop.objects.using(using).filter(owner_id=self.pk).exists():
            raise ValidationError({'role': 'A workshop owner must have the Workshop Admin role.'})
        if role != self.Role.CUSTOMER and self.workshop_customer_records.using(using).exists():
            raise ValidationError({'role': 'An account linked to workshop customers must have the Customer role.'})
        if role != self.Role.CUSTOMER and self.personal_vehicles.using(using).exists():
            raise ValidationError({'role': 'An account with personal vehicles must have the Customer role.'})
