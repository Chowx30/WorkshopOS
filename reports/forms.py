from django import forms

from job_cards.forms import style_fields

from .queries import PERIODS


class PeriodForm(forms.Form):
    period = forms.ChoiceField(choices=PERIODS.items())
    start = forms.DateField(required=False, label='Start date', widget=forms.DateInput(attrs={'type': 'date'}))
    end = forms.DateField(required=False, label='End date', widget=forms.DateInput(attrs={'type': 'date'}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        style_fields(self)

    def clean(self):
        data = super().clean()
        if data.get('period') == 'custom':
            start, end = data.get('start'), data.get('end')
            if not start or not end:
                raise forms.ValidationError('Choose both dates for a custom range.')
            if start > end or start.year < 2 or end.year > 9998:
                raise forms.ValidationError('Choose an end date on or after the start date within the supported range.')
        return data
