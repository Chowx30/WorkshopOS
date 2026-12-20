from decimal import Decimal
from uuid import uuid4

from django.core.validators import MinValueValidator, RegexValidator
from django.db import models, router, transaction
from django.db.models.functions import Lower, Trim

from .validation import DUPLICATE_PART_NUMBER, PART_NUMBER_CONSTRAINT


class InventoryItem(models.Model):
    workshop = models.ForeignKey('workshops.Workshop', on_delete=models.PROTECT, related_name='inventory_items')
    part_name = models.CharField(max_length=255, validators=[RegexValidator(r'\S', 'Enter a part name, not only whitespace.')])
    part_number = models.CharField(max_length=100, validators=[RegexValidator(r'\S', 'Enter a part number, not only whitespace.')])
    category = models.CharField(max_length=100, blank=True)
    brand = models.CharField(max_length=100, blank=True)
    description = models.TextField(blank=True)
    quantity = models.PositiveIntegerField(default=0, validators=[MinValueValidator(0)])
    reorder_level = models.PositiveIntegerField(default=0, validators=[MinValueValidator(0)])
    target_stock = models.PositiveIntegerField(null=True, blank=True, validators=[MinValueValidator(0)])
    unit_price = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), validators=[MinValueValidator(Decimal('0.00'))])
    billing_unit_price = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True, validators=[MinValueValidator(Decimal('0.00'))],
    )
    storage_location = models.CharField(max_length=100, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['part_name', 'pk']
        indexes = [models.Index(fields=['workshop', 'part_name'], name='inv_workshop_part_name_idx')]
        constraints = [
            # Match part numbers without case or surrounding spaces, within one workshop.
            models.UniqueConstraint('workshop', Lower(Trim('part_number')), name=PART_NUMBER_CONSTRAINT, violation_error_message=DUPLICATE_PART_NUMBER),
            models.CheckConstraint(condition=~models.Q(part_name=''), name='inv_part_name_not_empty'),
            models.CheckConstraint(condition=~models.Q(part_number=''), name='inv_part_number_not_empty'),
            models.CheckConstraint(condition=models.Q(quantity__gte=0), name='inv_quantity_nonnegative'),
            models.CheckConstraint(condition=models.Q(reorder_level__gte=0), name='inv_reorder_nonnegative'),
            models.CheckConstraint(condition=models.Q(target_stock__isnull=True) | models.Q(target_stock__gte=0), name='inv_target_nonnegative'),
            models.CheckConstraint(condition=models.Q(unit_price__gte=0), name='inv_price_nonnegative'),
            models.CheckConstraint(condition=models.Q(billing_unit_price__isnull=True) | models.Q(billing_unit_price__gte=0), name='inv_billing_price_nonnegative'),
        ]

    def save(self, force_insert=False, force_update=False, using=None, update_fields=None):
        using = using or router.db_for_write(type(self), instance=self)
        fields = {'quantity', 'reorder_level'}
        if update_fields is not None:
            update_fields = frozenset(update_fields)
            written = fields & update_fields
        else:
            written = fields.difference(self.get_deferred_fields()) if using == self._state.db else fields
        options = dict(force_insert=force_insert, force_update=force_update, using=using, update_fields=update_fields)
        if self.pk is None or force_insert or not written:
            return super().save(**options)
        from .queries import lock_inventory_rows
        from notifications.services import inventory_notification

        with transaction.atomic(using=using):
            previous = lock_inventory_rows(type(self).objects.using(using)).filter(pk=self.pk).values('quantity', 'reorder_level').first()
            result = super().save(**options)
            if previous:
                before = self._stock_code(**previous)
                current = type(self).objects.using(using).filter(pk=self.pk).values(*fields).get()
                after = self._stock_code(**current)
                if after != before and after in {'low_stock', 'out_of_stock'}:
                    inventory_notification(self, after, uuid4())
            return result

    @staticmethod
    def _stock_code(quantity, reorder_level):
        if quantity == 0:
            return 'out_of_stock'
        return 'low_stock' if quantity <= reorder_level else 'in_stock'

    @property
    def stock_status_code(self):
        return self._stock_code(self.quantity, self.reorder_level)

    @property
    def stock_status(self):
        return {'out_of_stock': 'Out of Stock', 'low_stock': 'Low Stock', 'in_stock': 'In Stock'}[self.stock_status_code]

    @property
    def total_value(self):
        # Decimal arithmetic keeps monetary values free of floating-point rounding.
        return (Decimal(self.quantity) * Decimal(self.unit_price)).quantize(Decimal('0.01'))

    def __str__(self):
        return f'{self.part_name} ({self.part_number})'
