from django.contrib.auth.models import AbstractUser
from django.db import models


# Preserve Django's authentication fields, user manager, and password hashing.
class User(AbstractUser):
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
