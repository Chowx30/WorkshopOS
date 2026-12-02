from django.contrib.auth.views import LogoutView
from django.urls import path

from .forms import LoginForm
from .views import CustomerRegistrationView, CustomerWelcomeView, RoleBasedLoginView, WorkshopOwnerRegistrationView

app_name = 'accounts'

# Keep Django's session handling, safe redirects, CSRF protection, and POST-only logout.
urlpatterns = [
    path('login/', RoleBasedLoginView.as_view(
        template_name='accounts/login.html',
        authentication_form=LoginForm,
    ), name='login'),
    path('logout/', LogoutView.as_view(), name='logout'),
    path('register/', CustomerRegistrationView.as_view(), name='register'),
    path('workshop/register/', WorkshopOwnerRegistrationView.as_view(), name='workshop_register'),
    path('customer/welcome/', CustomerWelcomeView.as_view(), name='customer_welcome'),
]
