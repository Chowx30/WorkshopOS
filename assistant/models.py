from uuid import uuid4

from django.conf import settings
from django.db import models


class ToolConfirmation(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    workshop = models.ForeignKey('workshops.Workshop', on_delete=models.CASCADE)
    action = models.CharField(max_length=32)
    # Keep a digest instead of storing a second copy of customer details.
    operation_digest = models.CharField(max_length=64)
    expires_at = models.DateTimeField(db_index=True)
    consumed_at = models.DateTimeField(null=True, blank=True)


class AssistantConversation(models.Model):
    session = models.OneToOneField('sessions.Session', on_delete=models.CASCADE)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    workshop = models.ForeignKey('workshops.Workshop', on_delete=models.CASCADE)
    state = models.JSONField(default=dict, blank=True)
    revision = models.PositiveIntegerField(default=0)
    lease = models.UUIDField(null=True, editable=False)
    lease_expires_at = models.DateTimeField(null=True, editable=False)


class GeminiWebQuota(models.Model):
    window = models.DateTimeField()
    requests = models.PositiveIntegerField(default=0)
