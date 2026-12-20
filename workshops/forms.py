from django import forms
from django.core.validators import RegexValidator

from .models import ServiceCategory, Workshop, WorkshopOperatingHours, WorkshopService
from .services import services_named, workshop_services
from .validation import DUPLICATE_SERVICE_NAME, operating_time_errors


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


class WorkshopFieldsMixin:
    def clean(self):
        cleaned_data = super().clean()
        if self.data.keys() - (self.fields.keys() | {'csrfmiddlewaretoken'}):
            raise forms.ValidationError('Submit only the fields shown on this form.')
        return cleaned_data


class WorkshopProfileForm(WorkshopFieldsMixin, WorkshopForm):
    location_fields = ('latitude', 'longitude', 'is_discoverable')

    class Meta(WorkshopForm.Meta):
        fields = (*WorkshopForm.Meta.fields, 'latitude', 'longitude', 'is_discoverable')
        labels = {'is_discoverable': 'Show in Find Workshops'}
        widgets = {
            **WorkshopForm.Meta.widgets,
            'latitude': forms.NumberInput(attrs={'min': -90, 'max': 90, 'inputmode': 'decimal'}),
            'longitude': forms.NumberInput(attrs={'min': -180, 'max': 180, 'inputmode': 'decimal'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['is_discoverable'].widget.attrs['class'] = 'form-check-input'
        if self.is_bound and not self.data.keys() & set(self.location_fields):
            # Older profile submissions leave the saved location and visibility intact.
            for field in self.location_fields:
                del self.fields[field]

    def save(self, commit=True):
        workshop = super().save(commit=False)
        if commit:
            workshop.save(update_fields=[*self.fields, 'updated_at'])
        return workshop


class WorkshopServiceForm(WorkshopFieldsMixin, forms.ModelForm):
    class Meta:
        model = WorkshopService
        fields = ('name', 'category', 'description', 'pricing_type', 'base_price', 'duration_minutes')
        widgets = {'description': forms.Textarea(attrs={'rows': 4})}
        labels = {'base_price': 'Base price (BDT)', 'duration_minutes': 'Estimated duration (minutes)'}
        help_texts = {'base_price': 'You can leave this empty for Price on inspection.'}

    def __init__(self, *args, workshop, **kwargs):
        super().__init__(*args, **kwargs)
        self.workshop = workshop
        if self.instance._state.adding:
            self.instance.workshop = workshop
        for field in self.fields.values():
            field.widget.attrs['class'] = 'form-select' if isinstance(field.widget, forms.Select) else 'form-control'

    def clean_name(self):
        name = self.cleaned_data['name']
        existing = services_named(workshop_services(self.workshop), name)
        if existing.exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError(DUPLICATE_SERVICE_NAME)
        return name


class ServiceFilterForm(forms.Form):
    q = forms.CharField(label='Search services', max_length=160, required=False, widget=forms.TextInput(attrs={
        'class': 'form-control', 'type': 'search', 'placeholder': 'Search by service name',
    }))
    category = forms.ChoiceField(required=False, choices=[('', 'All categories'), *ServiceCategory.choices], widget=forms.Select(attrs={'class': 'form-select'}))
    status = forms.ChoiceField(required=False, choices=[('', 'All statuses'), ('active', 'Active'), ('inactive', 'Inactive')], widget=forms.Select(attrs={'class': 'form-select'}))


class WorkshopDiscoveryForm(forms.Form):
    q = forms.CharField(label='Search workshops', max_length=160, required=False, widget=forms.TextInput(attrs={
        'class': 'form-control', 'type': 'search', 'placeholder': 'Workshop, area, city, or service',
    }))
    category = forms.ChoiceField(label='Service category', required=False, choices=[('', 'All categories'), *ServiceCategory.choices], widget=forms.Select(attrs={'class': 'form-select'}))
    open_now = forms.BooleanField(label='Open now', required=False, widget=forms.CheckboxInput(attrs={'class': 'form-check-input'}))


class ServiceStatusForm(WorkshopFieldsMixin, forms.Form):
    status = forms.ChoiceField(choices=[('active', 'Active'), ('inactive', 'Inactive')])


class WeeklyOperatingHoursForm(WorkshopFieldsMixin, forms.Form):
    day_fields = ('is_closed', 'opens_at', 'closes_at')

    def __init__(self, *args, schedule, **kwargs):
        super().__init__(*args, **kwargs)
        for day, _ in WorkshopOperatingHours.Weekday.choices:
            self.fields[f'is_closed_{day}'] = forms.BooleanField(
                label='Closed', required=False, widget=forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            )
            for name, label in (('opens_at', 'Opening time'), ('closes_at', 'Closing time')):
                self.fields[f'{name}_{day}'] = forms.TimeField(
                    label=label, required=False, input_formats=['%H:%M'],
                    widget=forms.TimeInput(format='%H:%M', attrs={'type': 'time', 'class': 'form-control'}),
                )
            if day in schedule:
                for field in self.day_fields:
                    self.initial[f'{field}_{day}'] = getattr(schedule[day], field)

    def day_rows(self):
        for day, label in WorkshopOperatingHours.Weekday.choices:
            yield {'label': label, 'closed': self[f'is_closed_{day}'], 'times': (self[f'opens_at_{day}'], self[f'closes_at_{day}'])}

    def clean(self):
        cleaned_data = super().clean()
        for day in WorkshopOperatingHours.Weekday.values:
            if any(f'{field}_{day}' not in cleaned_data for field in self.day_fields):
                continue
            values = {field: cleaned_data[f'{field}_{day}'] for field in self.day_fields}
            for field, error in operating_time_errors(**values).items():
                self.add_error(f'{field}_{day}', error)
        return cleaned_data

    def schedule(self):
        return {
            day: {field: self.cleaned_data[f'{field}_{day}'] for field in self.day_fields}
            for day in WorkshopOperatingHours.Weekday.values
        }
