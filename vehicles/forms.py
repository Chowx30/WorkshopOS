from django import forms
from django.utils.datastructures import MultiValueDict

from customers.models import WorkshopCustomer

from .models import Vehicle


class VehicleForm(forms.ModelForm):
    ownership_fields = {'workshop', 'workshop_id', 'customer_id', 'owner', 'owner_id', 'account', 'account_id'}

    class Meta:
        model = Vehicle
        fields = ('customer', 'registration_number', 'make', 'model', 'year', 'color')

    def __init__(self, *args, workshop, fixed_customer=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fixed_customer = fixed_customer
        if self.instance._state.adding:
            self.instance.workshop = workshop
        if 'customer' in self.fields:
            self.fields['customer'].queryset = WorkshopCustomer.objects.filter(workshop=workshop)
            if fixed_customer is not None:
                self.fields['customer'].queryset = self.fields['customer'].queryset.filter(pk=fixed_customer.pk)
                self.fields['customer'].disabled = True
        for field in self.fields.values():
            field.widget.attrs['class'] = 'form-select' if isinstance(field, forms.ModelChoiceField) else 'form-control'

    def clean(self):
        cleaned_data = super().clean()
        if self.ownership_fields.intersection(self.data):
            raise forms.ValidationError('Ownership fields cannot be submitted.')
        if self.fixed_customer is not None and 'customer' in self.data:
            values = self.data.getlist('customer') if isinstance(self.data, MultiValueDict) else [self.data['customer']]
            if [str(value) for value in values] != [str(self.fixed_customer.pk)]:
                raise forms.ValidationError('Select the customer from this profile.')
        return cleaned_data


class VehicleEditForm(VehicleForm):
    ownership_fields = VehicleForm.ownership_fields | {'customer'}

    class Meta(VehicleForm.Meta):
        fields = ('registration_number', 'make', 'model', 'year', 'color')

    def save(self, commit=True):
        vehicle = super().save(commit=False)
        if commit:
            vehicle.save(update_fields=[*self.Meta.fields, 'updated_at'])
        return vehicle


class VehicleDirectoryForm(forms.Form):
    q = forms.CharField(
        label='Search vehicles', max_length=255, required=False,
        widget=forms.TextInput(attrs={'class': 'form-control', 'type': 'search', 'placeholder': 'Registration, make, model or customer'}),
    )
    make = forms.CharField(max_length=100, required=False, widget=forms.Select(attrs={'class': 'form-select'}))
    year = forms.IntegerField(min_value=1, max_value=9999, required=False, widget=forms.Select(attrs={'class': 'form-select'}))

    def __init__(self, *args, makes, years, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['make'].widget.choices = [('', 'All makes'), *((make, make) for make in makes)]
        self.fields['year'].widget.choices = [('', 'All years'), *((year, year) for year in years)]
