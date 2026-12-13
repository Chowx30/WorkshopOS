from django import forms
from django.core.validators import RegexValidator

from .models import Workshop


validate_workshop_phone = RegexValidator(
    r'^\+?(?:[ ().-]*[0-9]){7,15}[ ().-]*$',
    'Enter a phone number with 7–15 digits; spaces, parentheses, dots and dashes are allowed.',
)


class WorkshopForm(forms.ModelForm):
    class Meta:
        model = Workshop
        # Accept profile details only; ownership and status are never form inputs.
        fields = ('name', 'description', 'phone', 'email', 'address', 'area', 'city')
        widgets = {
            'name': forms.TextInput(attrs={'autocomplete': 'organization'}),
            'description': forms.Textarea(attrs={'rows': 4}),
            'phone': forms.TextInput(attrs={'type': 'tel', 'autocomplete': 'tel'}),
            'email': forms.EmailInput(attrs={'autocomplete': 'email'}),
            'address': forms.Textarea(attrs={'rows': 3, 'autocomplete': 'street-address'}),
            'city': forms.TextInput(attrs={'autocomplete': 'address-level2'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['phone'].validators.append(validate_workshop_phone)
        # Reuse Bootstrap inputs while keeping Django's model field validation.
        for field in self.fields.values():
            field.widget.attrs['class'] = 'form-control'
