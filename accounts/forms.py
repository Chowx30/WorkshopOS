from django.contrib.auth.forms import AuthenticationForm, UserCreationForm

from .models import User


class LoginForm(AuthenticationForm):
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


class CustomerRegistrationForm(UserCreationForm):
    class Meta(UserCreationForm.Meta):
        model = User
        # Accept only public account details; privilege fields are never form inputs.
        fields = ('username', 'first_name', 'last_name', 'email')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Require customer details without changing the existing User model.
        for name in ('first_name', 'last_name', 'email'):
            self.fields[name].required = True
        self.fields['password2'].label = 'Confirm password'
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
        # Enforce customer privileges on the server, regardless of submitted extra fields.
        user.role = User.Role.CUSTOMER
        user.is_staff = False
        user.is_superuser = False
        if commit:
            user.save()
            self.save_m2m()
        return user
