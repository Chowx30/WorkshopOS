from django import forms

from customers.models import WorkshopCustomer
from vehicles.models import Vehicle

from .models import JobCard


def style_fields(form):
    # Apply the existing Bootstrap input styles to each field type.
    for field in form.fields.values():
        field.widget.attrs['class'] = 'form-select' if isinstance(field, (forms.ModelChoiceField, forms.ChoiceField)) else 'form-control'


class JobCardCreateForm(forms.ModelForm):
    class Meta:
        model = JobCard
        fields = ('customer', 'vehicle', 'complaint', 'status', 'estimated_completion')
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
        style_fields(self)


class JobCardEditForm(forms.ModelForm):
    original_status = forms.ChoiceField(choices=JobCard.Status.choices, required=False, widget=forms.HiddenInput)

    class Meta:
        model = JobCard
        # Customer, vehicle, workshop, and timestamps stay fixed after creation.
        fields = ('complaint', 'diagnosis', 'work_description', 'notes', 'status', 'estimated_completion')
        widgets = {
            **{name: forms.Textarea(attrs={'rows': 4}) for name in ('complaint', 'diagnosis', 'work_description', 'notes')},
            'estimated_completion': forms.DateTimeInput(format='%Y-%m-%dT%H:%M', attrs={'type': 'datetime-local'}),
        }
        labels = {'notes': 'Additional notes'}
        help_texts = {'estimated_completion': 'Optional. Dates and times use the workshop application time zone (UTC).'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial['original_status'] = self.initial.get('status')
        style_fields(self)

    def clean(self):
        data = super().clean()
        # Keep a newer status when the editor submitted the status it first displayed.
        if data.get('original_status') and data.get('status') == data['original_status']:
            data['status'] = self.initial['status']
        return data

    def save(self, commit=True):
        job = super().save(commit=False)
        if not commit:
            return job
        changed_fields = set(self.changed_data).intersection(self.Meta.fields)
        if job.status == self.initial['status']:
            changed_fields.discard('status')
        job.save(update_fields=changed_fields | {'updated_at'})
        return job


class JobStatusForm(forms.ModelForm):
    class Meta:
        model = JobCard
        fields = ('status',)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        style_fields(self)

    def save(self, commit=True):
        job = super().save(commit=False)
        if commit:
            job.save(update_fields={'status', 'updated_at'})
        return job


class JobFilterForm(forms.Form):
    q = forms.CharField(required=False, max_length=255, label='Search job cards', widget=forms.TextInput(attrs={'type': 'search', 'placeholder': 'Job ID, customer, registration, make or model'}))
    status = forms.ChoiceField(required=False, choices=[('', 'All statuses'), *JobCard.Status.choices])
    date_from = forms.DateField(required=False, label='Check-in from', widget=forms.DateInput(attrs={'type': 'date'}))
    date_to = forms.DateField(required=False, label='Check-in through', widget=forms.DateInput(attrs={'type': 'date'}))
    sort = forms.ChoiceField(required=False, label='Sort by', choices=[
        ('newest', 'Check-in Date (Newest)'), ('oldest', 'Check-in Date (Oldest)'),
    ])

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        style_fields(self)

    def clean(self):
        data = super().clean()
        if data.get('date_from') and data.get('date_to') and data['date_from'] > data['date_to']:
            raise forms.ValidationError('The start date must be on or before the end date.')
        return data
