from django import forms

from customers.models import WorkshopCustomer

from .models import Vehicle


class VehicleForm(forms.ModelForm):
    class Meta:
        model = Vehicle
        fields = ('customer', 'registration_number', 'make', 'model', 'year', 'color')

    def __init__(self, *args, workshop, **kwargs):
        super().__init__(*args, **kwargs)
        # Assign ownership on the server before model validation runs.
        self.instance.workshop = workshop
        self.fields['customer'].queryset = WorkshopCustomer.objects.filter(workshop=workshop)
        for field in self.fields.values():
            field.widget.attrs['class'] = 'form-select' if isinstance(field, forms.ModelChoiceField) else 'form-control'
