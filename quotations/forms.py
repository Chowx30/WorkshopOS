from django import forms

from accounts.portal_forms import AllowedFieldsMixin
from billing.forms import style_fields
from inventory.models import InventoryItem

from .models import Quotation, QuotationLine, ZERO


class FilterForm(forms.Form):
    q = forms.CharField(required=False, max_length=255, label='Search quotations')
    status = forms.ChoiceField(required=False, choices=[('', 'All statuses'), *Quotation.Status.choices])
    start = forms.DateField(required=False, label='From', widget=forms.DateInput(attrs={'type': 'date'}))
    end = forms.DateField(required=False, label='Through', widget=forms.DateInput(attrs={'type': 'date'}))

    def __init__(self, *args, customer=False, **kwargs):
        super().__init__(*args, **kwargs)
        if customer:
            self.fields['status'].choices = [(value, label) for value, label in self.fields['status'].choices if value != 'draft']
        style_fields(self)

    def clean(self):
        data = super().clean()
        start, end = data.get('start'), data.get('end')
        if any(value and not 2 <= value.year <= 9998 for value in (start, end)):
            raise forms.ValidationError('Choose dates within the supported calendar range.')
        if start and end and start > end:
            raise forms.ValidationError('Choose an end date on or after the start date.')
        return data


class DraftForm(forms.Form):
    token = forms.CharField(max_length=64, widget=forms.HiddenInput)
    discount = forms.DecimalField(min_value=ZERO, decimal_places=2, max_digits=14, label='Discount (BDT)')
    validity_days = forms.IntegerField(min_value=1, max_value=365, label='Validity (days from sending)')
    remarks = forms.CharField(required=False, max_length=2000, widget=forms.Textarea(attrs={'rows': 2}), label='Customer-visible remarks')
    terms = forms.CharField(required=False, max_length=2000, widget=forms.Textarea(attrs={'rows': 2}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        style_fields(self)


class QuoteLineForm(forms.Form):
    kind = forms.ChoiceField(choices=QuotationLine.Kind.choices, initial=QuotationLine.Kind.LABOUR)
    item_id = forms.ModelChoiceField(queryset=InventoryItem.objects.none(), required=False, label='Inventory item for a proposed part')
    description = forms.CharField(max_length=255, required=False, help_text='Leave blank to use the selected part name.')
    quantity = forms.IntegerField(min_value=1, max_value=2_147_483_647, initial=1)
    unit_price = forms.DecimalField(required=False, min_value=ZERO, max_digits=12, decimal_places=2, label='Unit price (BDT)',
                                    help_text='For parts, leave blank to use the customer billing price.')

    def __init__(self, *args, workshop, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['item_id'].queryset = workshop.inventory_items.all()
        style_fields(self)


QuoteLineSet = forms.formset_factory(QuoteLineForm, can_delete=True, extra=1, max_num=30, validate_max=True, absolute_max=30)


class ConfirmForm(AllowedFieldsMixin, forms.Form):
    token = forms.CharField(max_length=64, widget=forms.HiddenInput)
    confirmed = forms.BooleanField(label='I reviewed the quotation and confirm this action.')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        style_fields(self)
        self.fields['confirmed'].widget.attrs['class'] = 'form-check-input'


class ConvertForm(ConfirmForm):
    invoice_token = forms.CharField(max_length=64, required=False, widget=forms.HiddenInput)


class RejectForm(ConfirmForm):
    reason = forms.CharField(required=False, max_length=1000, widget=forms.Textarea(attrs={'rows': 3}), label='Reason for rejection')


class OfflineForm(RejectForm):
    decision = forms.ChoiceField(choices=[('approved', 'Approved'), ('rejected', 'Rejected')])
    source = forms.ChoiceField(
        choices=[(key, label) for key, label in Quotation.Source.choices if key != Quotation.Source.PORTAL],
        label='Verified approval source',
    )
