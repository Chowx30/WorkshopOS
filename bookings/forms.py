from datetime import date
from uuid import uuid4

from django import forms
from django.utils import timezone

from workshops.forms import WorkshopFieldsMixin, validate_workshop_phone
from workshops.models import WorkshopService
from workshops.operating_hours import WORKSHOP_TIME_ZONE

from .models import ServiceBooking


class BookingForm(WorkshopFieldsMixin, forms.Form):
    service = forms.ModelChoiceField(queryset=None, widget=forms.Select(attrs={'class': 'form-select'}))
    personal_vehicle = forms.ModelChoiceField(label='Vehicle from My Garage', queryset=None, widget=forms.Select(attrs={'class': 'form-select'}))
    contact_name = forms.CharField(label='Contact name', max_length=255, widget=forms.TextInput(attrs={'autocomplete': 'name'}))
    contact_phone = forms.CharField(label='Contact phone', max_length=32, validators=[validate_workshop_phone], widget=forms.TextInput(attrs={'type': 'tel', 'autocomplete': 'tel'}))
    contact_email = forms.EmailField(label='Contact email', required=False, widget=forms.EmailInput(attrs={'autocomplete': 'email'}))
    appointment_date = forms.DateField(label='Preferred date', widget=forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'}), input_formats=['%Y-%m-%d'])
    appointment_time = forms.TimeField(label='Preferred time', widget=forms.TimeInput(format='%H:%M', attrs={'type': 'time'}), input_formats=['%H:%M'])
    complaint = forms.CharField(label='Complaint or service request', max_length=4000, widget=forms.Textarea(attrs={'rows': 4}))
    submission_token = forms.UUIDField(widget=forms.HiddenInput)

    def __init__(self, *args, workshop, customer, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['service'].queryset = WorkshopService.objects.filter(workshop=workshop, is_active=True)
        self.fields['personal_vehicle'].queryset = customer.personal_vehicles.all()
        self.fields['appointment_date'].widget.attrs['min'] = timezone.localdate(timezone=WORKSHOP_TIME_ZONE).isoformat()
        self.initial.setdefault('submission_token', uuid4())
        for field in self.visible_fields():
            field.field.widget.attrs.setdefault('class', 'form-control')


class BookingSearchForm(forms.Form):
    q = forms.CharField(label='Search bookings', max_length=180, required=False, widget=forms.TextInput(attrs={'type': 'search', 'class': 'form-control'}))
    status = forms.ChoiceField(choices=[('', 'All statuses'), *ServiceBooking.Status.choices], required=False, widget=forms.Select(attrs={'class': 'form-select'}))
    period = forms.ChoiceField(label='Appointments', choices=[('', 'All appointments'), ('upcoming', 'Upcoming'), ('previous', 'Previous')], required=False, widget=forms.Select(attrs={'class': 'form-select'}))


class WorkshopBookingSearchForm(BookingSearchForm):
    date = forms.DateField(label='Appointment date', required=False, widget=forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date', 'class': 'form-control'}))

    def clean_date(self):
        value = self.cleaned_data['date']
        if value == date.max or value == date.min:
            raise forms.ValidationError('Choose an appointment date within the supported calendar range.')
        return value


class ConfirmationForm(WorkshopFieldsMixin, forms.Form):
    confirmed = forms.BooleanField(label='Confirm this action', widget=forms.CheckboxInput(attrs={'class': 'form-check-input'}))


class CancellationForm(ConfirmationForm):
    reason = forms.CharField(label='Cancellation reason (optional)', max_length=1000, required=False, widget=forms.Textarea(attrs={'rows': 3, 'class': 'form-control'}))


class RejectionForm(ConfirmationForm):
    reason = forms.CharField(label='Rejection reason', max_length=1000, widget=forms.Textarea(attrs={'rows': 3, 'class': 'form-control'}))


class ConversionForm(ConfirmationForm):
    customer = forms.ChoiceField(label='Workshop customer record', widget=forms.Select(attrs={'class': 'form-select'}))
    vehicle = forms.ChoiceField(label='Workshop vehicle record', widget=forms.Select(attrs={'class': 'form-select'}))
    separate_records = forms.BooleanField(label='I want to create separate records if similar records exist', required=False,
                                         widget=forms.CheckboxInput(attrs={'class': 'form-check-input'}))

    def __init__(self, *args, options, **kwargs):
        super().__init__(*args, **kwargs)
        customers = [(str(customer.pk), f'{customer.full_name} (record {customer.pk})') for customer in options['customers']]
        customers = customers or [('new', 'Create a linked workshop customer')]
        vehicles = [(str(vehicle.pk), f'{vehicle} · {vehicle.customer.full_name} (customer {vehicle.customer_id})') for vehicle in options['vehicles']]
        if not options['associated']:
            vehicles.append(('new', 'Create a workshop vehicle and link it'))
        for key, choices in (('customer', customers), ('vehicle', vehicles)):
            self.fields[key].choices = choices if len(choices) == 1 else [('', 'Select a record'), *choices]
            if len(choices) == 1:
                self.initial[key] = choices[0][0]
