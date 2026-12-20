from django import forms
from django.contrib.auth.forms import PasswordChangeForm

from accounts.portal_forms import AllowedFieldsMixin
from job_cards.forms import style_fields

from .models import AccountPreferences, DocumentDefaults


class WorkspacePasswordForm(AllowedFieldsMixin, PasswordChangeForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        style_fields(self)


class NotificationPreferencesForm(AllowedFieldsMixin, forms.ModelForm):
    class Meta:
        model = AccountPreferences
        fields = ('booking_updates', 'quotation_updates', 'repair_updates', 'billing_updates', 'inventory_alerts')
        labels = {'billing_updates': 'Invoice and payment updates', 'repair_updates': 'Repair updates and alerts'}

    def __init__(self, *args, owner, **kwargs):
        super().__init__(*args, **kwargs)
        if not owner:
            del self.fields['inventory_alerts']
        for field in self.fields.values():
            field.widget.attrs['class'] = 'form-check-input'


class DocumentDefaultsForm(AllowedFieldsMixin, forms.ModelForm):
    class Meta:
        model = DocumentDefaults
        fields = ('quotation_validity_days', 'quotation_terms', 'invoice_footer', 'payment_instructions')
        widgets = {name: forms.Textarea(attrs={'rows': 3}) for name in fields if name != 'quotation_validity_days'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        style_fields(self)


class AssistantPreferencesForm(AllowedFieldsMixin, forms.ModelForm):
    spoken_replies = forms.TypedChoiceField(
        choices=(('auto', 'Speak in Voice Mode'), ('on', 'Speak in both modes'), ('off', 'Keep replies on screen')),
        coerce={'auto': None, 'on': True, 'off': False}.__getitem__,
    )

    class Meta:
        model = AccountPreferences
        fields = ('spoken_replies', 'assistant_mode')
        labels = {'assistant_mode': 'Preferred assistant interface'}
        help_texts = {'assistant_mode': 'Voice mode still requires you to select Start Voice Mode.'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        style_fields(self)
        self.initial['spoken_replies'] = {None: 'auto', True: 'on', False: 'off'}[self.instance.spoken_replies]
