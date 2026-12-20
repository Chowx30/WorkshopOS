from django.db import models


class RequestLimit(models.Model):
    key = models.CharField(primary_key=True, max_length=64)
    expires_at = models.DateTimeField(db_index=True)
    attempts = models.PositiveIntegerField(default=0)


class DemoDataset(models.Model):
    key = models.CharField(primary_key=True, max_length=64)
    workshop_ids = models.JSONField(default=list)
    account_ids = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)
