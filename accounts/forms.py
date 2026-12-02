from django import forms
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django.core.validators import RegexValidator

from workshops.forms import WorkshopForm

from .models import User


class LoginForm(AuthenticationForm):
    # Older clients may omit the selector; any supplied choice must match the stored role.
    account_type = forms.ChoiceField(
        choices=[(User.Role.CUSTOMER, 'Car Owner'), (User.Role.WORKSHOP_ADMIN, 'Workshop Owner')],
        required=False, initial=User.Role.CUSTOMER, label='Sign in as',
        widget=forms.RadioSelect(attrs={'class': 'auth-account-radio'}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Style Django's fields without changing its credential validation.
        self.fields['username'].widget.attrs.update({
            'class': 'form-control',
            'placeholder': 'Enter your username',
            'autocomplete': 'username',
        })
        self.fields['password'].widget.attrs.update({
            'class': 'form-control',
            'placeholder': 'Enter your password',
        })

    def clean(self):
        data = super().clean()
        account_type = data.get('account_type')
        if self.user_cache is not None and (
            'account_type' in self.errors or account_type and self.user_cache.role != account_type
        ):
            # Use the same error as invalid credentials without changing the account or session.
            self.user_cache = None
            raise self.get_invalid_login_error()
        return data


class CustomerRegistrationForm(UserCreationForm):
    registration_role = User.Role.CUSTOMER

    class Meta(UserCreationForm.Meta):
        model = User
        # Accept only public account details; privilege fields are never form inputs.
        fields = ('username', 'first_name', 'last_name', 'email')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Require public account details without changing the existing User model.
        for name in ('first_name', 'last_name', 'email'):
            self.fields[name].required = True
        self.fields['password2'].label = 'Confirm password'
        self.order_fields(('first_name', 'last_name', 'username', 'email', 'password1', 'password2'))
        autocomplete = {
            'username': 'username',
            'first_name': 'given-name',
            'last_name': 'family-name',
            'email': 'email',
            'password1': 'new-password',
            'password2': 'new-password',
        }
        # Reuse the authentication styling while keeping Django's validation and widgets.
        for name, field in self.fields.items():
            field.widget.attrs.update({
                'class': 'form-control',
                'placeholder': field.label,
                'autocomplete': autocomplete[name],
            })

    def save(self, commit=True):
        user = super().save(commit=False)
        # The form class sets the new account's role; submitted privilege fields are ignored.
        user.role = self.registration_role
        user.is_staff = False
        user.is_superuser = False
        if commit:
            user.save()
            self.save_m2m()
        return user


class WorkshopOwnerRegistrationForm(CustomerRegistrationForm):
    # A new business owner receives no Django staff or superuser privileges.
    registration_role = User.Role.WORKSHOP_ADMIN


class WorkshopRegistrationForm(WorkshopForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Public onboarding needs contact details; the existing profile form stays unchanged.
        self.order_fields(('name', 'phone', 'email', 'address', 'area', 'city', 'description'))
        for name, field in self.fields.items():
            field.required = name != 'description'
            field.label = f'Workshop {name}' if name in ('name', 'phone', 'email', 'address') else name.capitalize()
        self.fields['phone'].validators.append(RegexValidator(
            r'^\+?(?:[ ().-]*[0-9]){7,15}[ ().-]*$',
            'Enter a phone number with 7–15 digits; spaces, parentheses, dots and dashes are allowed.',
        ))
