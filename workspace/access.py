from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect

from accounts.models import User
from workshops.models import Workshop


def business_access(view=None, *, owner=False):
    def decorate(handler):
        @never_cache
        @csrf_protect
        @login_required
        @wraps(handler)
        def checked(request, *args, **kwargs):
            roles = (User.Role.WORKSHOP_ADMIN,) if owner else (User.Role.WORKSHOP_ADMIN, User.Role.CUSTOMER)
            if not request.user.is_active or request.user.role not in roles:
                raise PermissionDenied
            return handler(request, *args, **kwargs)
        return checked
    return decorate(view) if view else decorate


def owner_workshop(user):
    return get_object_or_404(Workshop, owner=user)


def page_context(request, **values):
    return {'customer_workspace': request.user.role == User.Role.CUSTOMER, **values}
