from decimal import Decimal
from uuid import uuid4

from django import forms

from job_cards.forms import style_fields
from workshops.forms import WorkshopFieldsMixin

from .models import Invoice, InvoiceLine, Payment, ZERO
from .services import MAX_CHARGES


class InvoiceFilterForm(forms.Form):
    q = forms.CharField(required=False, max_length=255, label='Search invoices')
    status = forms.ChoiceField(required=False, choices=[('', 'All statuses'), ('draft', 'Draft'), *Invoice.PaymentStatus.choices])

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        style_fields(self)


class IssueInvoiceForm(WorkshopFieldsMixin, forms.Form):
    revision = forms.CharField(max_length=64, widget=forms.HiddenInput)


class InvoiceDiscountForm(forms.Form):
    discount = forms.DecimalField(
        min_value=ZERO, max_digits=14, decimal_places=2, label='Discount (BDT)', widget=forms.NumberInput(attrs={'class': 'form-control'}),
    )
    revision = forms.CharField(max_length=64, widget=forms.HiddenInput)


class ChargeForm(forms.Form):
    kind = forms.ChoiceField(label='Charge type', choices=InvoiceLine.Kind.choices[:2], initial=InvoiceLine.Kind.LABOUR)
    description = forms.CharField(max_length=255)
    quantity = forms.IntegerField(min_value=1, max_value=10000, initial=1)
    unit_price = forms.DecimalField(min_value=ZERO, max_digits=12, decimal_places=2, label='Unit price (BDT)')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        style_fields(self)

ChargeFormSet = forms.formset_factory(ChargeForm, can_delete=True, extra=1, max_num=MAX_CHARGES, validate_max=True, absolute_max=MAX_CHARGES)


class PaymentForm(WorkshopFieldsMixin, forms.Form):
    amount = forms.DecimalField(min_value=Decimal('0.01'), max_digits=14, decimal_places=2, label='Amount (BDT)')
    method = forms.ChoiceField(choices=Payment.Method.choices)
    transaction_reference = forms.CharField(max_length=100, required=False)
    token = forms.UUIDField(initial=uuid4, widget=forms.HiddenInput)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        style_fields(self)
