from uuid import uuid4

from django import forms
from django.db.models import Q

from customers.models import WorkshopCustomer
from inventory.validation import MAX_STOCK
from vehicles.models import Vehicle
from workshops.forms import WorkshopFieldsMixin
from workshops.models import Technician

from .models import JobCard


def style_fields(form):
    # Apply the existing Bootstrap input styles to each field type.
    for field in form.fields.values():
        field.widget.attrs['class'] = 'form-select' if isinstance(field, (forms.ModelChoiceField, forms.ChoiceField)) else 'form-control'


def technician_choices(workshop, assigned=None):
    return Technician.objects.filter(workshop=workshop).filter(Q(is_active=True) | Q(pk=assigned))


class JobCardCreateForm(forms.ModelForm):
    class Meta:
        model = JobCard
        fields = ('customer', 'vehicle', 'complaint', 'status', 'estimated_completion', 'technician')
        widgets = {
            'complaint': forms.Textarea(attrs={'rows': 5}),
            'estimated_completion': forms.DateTimeInput(format='%Y-%m-%dT%H:%M', attrs={'type': 'datetime-local'}),
        }
        help_texts = {'estimated_completion': 'Optional. Dates and times use the workshop application time zone (UTC).'}

    def __init__(self, *args, workshop, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.workshop = workshop
        self.fields['customer'].queryset = WorkshopCustomer.objects.filter(workshop=workshop)
        selected = self.data.get(self.add_prefix('customer')) if self.is_bound else self.initial.get('customer')
        selected_id = getattr(selected, 'pk', selected)
        try:
            selected_id = int(selected_id)
            if not 0 < selected_id <= 9223372036854775807:
                selected_id = None
        except (TypeError, ValueError):
            selected_id = None
        # A forged vehicle ID fails field validation even when it belongs to another owned customer.
        self.fields['vehicle'].queryset = Vehicle.objects.filter(workshop=workshop, customer_id=selected_id)
        self.fields['vehicle'].empty_label = 'Select a customer, then a vehicle'
        self.fields['technician'].queryset = technician_choices(workshop)
        style_fields(self)

    def save(self, commit=True, *, actor=None):
        job = super().save(commit=False)
        if commit:
            job.save(actor=actor)
        return job


class JobCardEditForm(forms.ModelForm):
    original_status = forms.ChoiceField(choices=JobCard.Status.choices, required=False, widget=forms.HiddenInput)
    original_technician = forms.IntegerField(required=False, min_value=0, max_value=9223372036854775807, widget=forms.HiddenInput)

    class Meta:
        model = JobCard
        # Customer, vehicle, workshop, and timestamps stay fixed after creation.
        fields = ('complaint', 'diagnosis', 'work_description', 'notes', 'status', 'estimated_completion', 'technician')
        widgets = {
            **{name: forms.Textarea(attrs={'rows': 4}) for name in ('complaint', 'diagnosis', 'work_description', 'notes')},
            'estimated_completion': forms.DateTimeInput(format='%Y-%m-%dT%H:%M', attrs={'type': 'datetime-local'}),
        }
        labels = {'notes': 'Additional notes'}
        help_texts = {'estimated_completion': 'Optional. Dates and times use the workshop application time zone (UTC).'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial['original_status'] = self.initial.get('status')
        self.initial['original_technician'] = self.instance.technician_id or 0
        self.initial['technician'] = self.instance.technician_id or ''
        if self.is_bound and self.add_prefix('technician') not in self.data:
            # Existing AI edits and older submissions leave the assignment in place.
            del self.fields['technician']
        else:
            self.fields['technician'].queryset = technician_choices(self.instance.workshop_id, self.instance.technician_id)
        style_fields(self)

    def clean(self):
        data = super().clean()
        # Keep a newer status when the editor submitted the status it first displayed.
        if data.get('original_status') and data.get('status') == data['original_status']:
            data['status'] = self.initial['status']
        if 'technician' in data and data.get('original_technician') is not None and (
            getattr(data['technician'], 'pk', 0) == data['original_technician']
        ):
            data['technician'] = self.instance.technician
        return data

    def save(self, commit=True, *, actor=None):
        job = super().save(commit=False)
        if not commit:
            return job
        changed_fields = set(self.changed_data).intersection(self.Meta.fields)
        if job.status == self.initial['status']:
            changed_fields.discard('status')
        if (job.technician_id or '') == self.initial['technician']:
            changed_fields.discard('technician')
        job.save(update_fields=changed_fields | {'updated_at'}, actor=actor)
        return job


class JobStatusForm(forms.ModelForm):
    class Meta:
        model = JobCard
        fields = ('status',)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        style_fields(self)

    def save(self, commit=True, *, actor=None):
        job = super().save(commit=False)
        if commit:
            job.save(update_fields={'status', 'updated_at'}, actor=actor)
        return job


class JobFilterForm(forms.Form):
    q = forms.CharField(required=False, max_length=255, label='Search job cards', widget=forms.TextInput(attrs={'type': 'search', 'placeholder': 'Job ID, customer, registration, make or model'}))
    status = forms.ChoiceField(required=False, choices=[('', 'All statuses'), *JobCard.Status.choices])
    technician = forms.ModelChoiceField(queryset=Technician.objects.none(), required=False, empty_label='All technicians')
    unassigned = forms.BooleanField(required=False, label='Unassigned only')
    open_only = forms.BooleanField(required=False, label='Active jobs only')
    date_from = forms.DateField(required=False, label='Check-in from', widget=forms.DateInput(attrs={'type': 'date'}))
    date_to = forms.DateField(required=False, label='Check-in through', widget=forms.DateInput(attrs={'type': 'date'}))
    sort = forms.ChoiceField(required=False, label='Sort by', choices=[
        ('newest', 'Check-in Date (Newest)'), ('oldest', 'Check-in Date (Oldest)'),
    ])

    def __init__(self, *args, workshop=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['technician'].queryset = Technician.objects.filter(workshop=workshop)
        style_fields(self)
        for name in ('unassigned', 'open_only'):
            self.fields[name].widget.attrs['class'] = 'form-check-input'

    def clean(self):
        data = super().clean()
        if data.get('date_from') and data.get('date_to') and data['date_from'] > data['date_to']:
            raise forms.ValidationError('The start date must be on or before the end date.')
        return data


class PartQuantityForm(WorkshopFieldsMixin, forms.Form):
    item_id = forms.IntegerField(min_value=1, max_value=9223372036854775807, widget=forms.HiddenInput)
    quantity = forms.IntegerField(min_value=0, max_value=MAX_STOCK)
    revision = forms.IntegerField(min_value=0, max_value=9223372036854775807, widget=forms.HiddenInput)
    token = forms.UUIDField(widget=forms.HiddenInput)


class ProgressUpdateForm(WorkshopFieldsMixin, forms.Form):
    message = forms.CharField(max_length=2000, label='Customer-visible update', widget=forms.Textarea(attrs={'rows': 3}))
    token = forms.UUIDField(widget=forms.HiddenInput, initial=uuid4)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        style_fields(self)
