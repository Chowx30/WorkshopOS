from decimal import Decimal

from django.core.validators import MinValueValidator, RegexValidator
from django.db import models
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

    @property
    def stock_status_code(self):
        # Zero stock takes precedence even when the reorder level is also zero.
        if self.quantity == 0:
            return 'out_of_stock'
        if self.quantity <= self.reorder_level:
            return 'low_stock'
        return 'in_stock'

    @property
    def stock_status(self):
        return {'out_of_stock': 'Out of Stock', 'low_stock': 'Low Stock', 'in_stock': 'In Stock'}[self.stock_status_code]

    @property
    def total_value(self):
        # Decimal arithmetic keeps monetary values free of floating-point rounding.
        return (Decimal(self.quantity) * Decimal(self.unit_price)).quantize(Decimal('0.01'))

    def __str__(self):
        return f'{self.part_name} ({self.part_number})'
