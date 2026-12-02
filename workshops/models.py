from django.conf import settings
from django.core.validators import RegexValidator
from django.db import models


class Workshop(models.Model):
    # Require a real name while allowing different workshops to share it.
    name = models.CharField(
        max_length=255,
        validators=[RegexValidator(r'\S', 'Workshop name cannot contain only whitespace.')],
    )
    # Each user can own at most one workshop, and deleting their account is protected.
    owner = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='workshop',
        # Model validation and generated forms accept only workshop administrators.
        limit_choices_to={'role': 'workshop_admin'},
    )
    # Contact and location details can be filled in after the workshop is created.
    description = models.TextField(blank=True)
    phone = models.CharField(max_length=32, blank=True)
    email = models.EmailField(blank=True)
    address = models.TextField(blank=True)
    area = models.CharField(max_length=100, blank=True)
    city = models.CharField(max_length=100, blank=True)
    is_active = models.BooleanField(default=True)
    # Django records creation time once and updates the modification time on save.
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        # Use the primary key to keep ordering stable when names are the same.
        ordering = ['name', 'pk']

    def __str__(self):
        # Show the workshop name in forms, logs, and the Django shell.
        return self.name
