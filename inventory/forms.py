from django import forms

from .models import InventoryItem


class InventoryItemForm(forms.ModelForm):
    class Meta:
        model = InventoryItem
        # Workshop ownership and timestamps are never editable form inputs.
        fields = ('part_name', 'part_number', 'category', 'brand', 'description', 'quantity', 'reorder_level', 'target_stock', 'unit_price', 'billing_unit_price', 'storage_location')
        widgets = {'description': forms.Textarea(attrs={'rows': 3})}
        labels = {'unit_price': 'Unit price (BDT)', 'billing_unit_price': 'Customer billing price (BDT)'}
        help_texts = {'billing_unit_price': 'Set the customer price before issuing this part to a job. Enter zero for a free part.'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs['class'] = 'form-control'
        self.fields['unit_price'].widget.attrs['step'] = '0.01'
        if self.is_bound and self.add_prefix('billing_unit_price') not in self.data:
            del self.fields['billing_unit_price']
        else:
            self.fields['billing_unit_price'].widget.attrs['step'] = '0.01'
        self.fields['quantity'].show_hidden_initial = not self.instance._state.adding

    def clean_quantity(self):
        quantity = self.cleaned_data['quantity']
        initial_key = self.add_initial_prefix('quantity')
        if self.instance._state.adding or initial_key not in self.data:
            return quantity
        conflict = 'Stock changed since you opened this item. Reload the item before changing stock.'
        try:
            original = self.fields['quantity'].clean(self.data[initial_key])
        except forms.ValidationError as error:
            raise forms.ValidationError(conflict) from error
        # A metadata edit should keep any stock change made while the form was open.
        if quantity == original:
            return self.instance.quantity
        if original != self.instance.quantity:
            raise forms.ValidationError(conflict)
        return quantity


class InventoryFilterForm(forms.Form):
    q = forms.CharField(required=False, max_length=255, label='Search inventory', widget=forms.TextInput(attrs={'type': 'search', 'placeholder': 'Search parts, numbers, brands or categories'}))
    status = forms.ChoiceField(required=False, choices=[('all', 'All Items'), ('in_stock', 'In Stock'), ('low_stock', 'Low Stock'), ('out_of_stock', 'Out of Stock')])
    category = forms.ChoiceField(required=False)
    brand = forms.ChoiceField(required=False)
    location = forms.ChoiceField(required=False, label='Storage location')
    recent = forms.BooleanField(required=False, label='Added in the last 7 days')
    sort = forms.ChoiceField(required=False, choices=[
        ('part_name', 'Part Name (A–Z)'), ('-part_name', 'Part Name (Z–A)'),
        ('quantity', 'Stock (Low–High)'), ('-quantity', 'Stock (High–Low)'),
        ('unit_price', 'Price (Low–High)'), ('-unit_price', 'Price (High–Low)'),
    ])

    def __init__(self, *args, queryset=None, **kwargs):
        super().__init__(*args, **kwargs)
        queryset = queryset if queryset is not None else InventoryItem.objects.none()
        # Filter options come only from the authenticated workshop's inventory.
        for name, field_name, label in (
            ('category', 'category', 'All Categories'), ('brand', 'brand', 'All Brands'),
            ('location', 'storage_location', 'All Locations'),
        ):
            values = queryset.exclude(**{field_name: ''}).order_by(field_name).values_list(field_name, flat=True).distinct()
            self.fields[name].choices = [('', label), *((value, value) for value in values)]
        for name, field in self.fields.items():
            field.widget.attrs['class'] = 'form-check-input' if name == 'recent' else ('form-control' if name == 'q' else 'form-select')
