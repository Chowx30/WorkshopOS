from django import forms

from vehicles.associations import available_workshop_vehicles
from vehicles.models import PersonalVehicle

from .models import User


class AllowedFieldsMixin:
    def clean(self):
        cleaned_data = super().clean()
        if self.data.keys() - (self.fields.keys() | {'csrfmiddlewaretoken'}):
            raise forms.ValidationError('Only the fields shown on this form can be submitted.')
        return cleaned_data


class PersonalProfileForm(AllowedFieldsMixin, forms.ModelForm):
    class Meta:
        model = User
        fields = ('first_name', 'last_name', 'username', 'email')
        widgets = {
            'first_name': forms.TextInput(attrs={'class': 'form-control', 'autocomplete': 'given-name'}),
            'last_name': forms.TextInput(attrs={'class': 'form-control', 'autocomplete': 'family-name'}),
            'username': forms.TextInput(attrs={'class': 'form-control', 'autocomplete': 'username'}),
            'email': forms.EmailInput(attrs={'class': 'form-control', 'autocomplete': 'email'}),
        }

    def clean_username(self):
        username = User.normalize_username(self.cleaned_data['username'])
        if username != self.instance.username and User.objects.filter(username__iexact=username).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError(User._meta.get_field('username').error_messages['unique'], code='unique')
        return username


class PersonalVehicleForm(AllowedFieldsMixin, forms.ModelForm):
    class Meta:
        model = PersonalVehicle
        fields = ('registration_number', 'make', 'model', 'year', 'color')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs['class'] = 'form-control'


class LinkCodeForm(AllowedFieldsMixin, forms.Form):
    code = forms.RegexField(
        r'\A[A-Za-z0-9_-]{32}\Z', max_length=32, label='Linking code',
        widget=forms.PasswordInput(attrs={'class': 'form-control', 'autocomplete': 'off', 'spellcheck': 'false'}),
    )


class LinkConfirmationForm(AllowedFieldsMixin, forms.Form):
    confirmation = forms.RegexField(r'\A[A-Za-z0-9_-]{32}\Z', max_length=32, widget=forms.HiddenInput)


class WorkshopVehicleChoice(forms.ModelChoiceField):
    def label_from_instance(self, vehicle):
        return f'{vehicle} · {vehicle.workshop.name}'


class VehicleAssociationForm(AllowedFieldsMixin, forms.Form):
    workshop_vehicle = WorkshopVehicleChoice(
        queryset=None, widget=forms.Select(attrs={'class': 'form-select'}), label='Workshop vehicle',
    )

    def __init__(self, *args, account, personal_vehicle, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['workshop_vehicle'].queryset = available_workshop_vehicles(account, personal_vehicle).select_related('workshop').only(
            'registration_number', 'make', 'model', 'workshop__name',
        )
