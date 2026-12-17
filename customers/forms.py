from django import forms

from .models import WorkshopCustomer


class WorkshopCustomerForm(forms.ModelForm):
    class Meta:
        model = WorkshopCustomer
        # Workshop ownership and the optional account link are never accepted from a form.
        fields = ('full_name', 'phone', 'email', 'address', 'city', 'preferred_contact_method', 'notes')
        widgets = {
            'full_name': forms.TextInput(attrs={'autocomplete': 'name'}),
            'phone': forms.TextInput(attrs={'type': 'tel', 'autocomplete': 'tel'}),
            'email': forms.EmailInput(attrs={'autocomplete': 'email'}),
            'address': forms.Textarea(attrs={'rows': 3, 'autocomplete': 'street-address'}),
            'city': forms.TextInput(attrs={'autocomplete': 'address-level2'}),
            'notes': forms.Textarea(attrs={'rows': 5}),
        }
        labels = {'notes': 'Workshop notes'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Reuse the existing Bootstrap form styles, including its select control.
        for name, field in self.fields.items():
            field.widget.attrs['class'] = 'form-select' if name == 'preferred_contact_method' else 'form-control'
        self.fields['preferred_contact_method'].choices = [
            ('', 'No preference'), *WorkshopCustomer.ContactMethod.choices,
        ]


class CustomerSearchForm(forms.Form):
    # Bound search length on the server as well as in the input element.
    q = forms.CharField(required=False, max_length=255, label='Search customers', widget=forms.TextInput(attrs={
        'type': 'search', 'class': 'form-control', 'placeholder': 'Search by name, phone or email',
    }))


class WorkshopCustomerUpdateForm(WorkshopCustomerForm):
    def save(self, commit=True):
        customer = super().save(commit=False)
        if commit:
            # A concurrent code redemption may have linked the account since the form was loaded.
            customer.save(update_fields=[*self.Meta.fields, 'updated_at'])
        return customer
