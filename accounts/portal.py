import secrets

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.generic import CreateView, DetailView, ListView, TemplateView, UpdateView

from config.db_errors import is_unique_conflict
from customers.linking import (
    REDEMPTION_LIMIT, UNAVAILABLE_MESSAGE, LinkUnavailable, code_digest, link_preview, redeem_link_code, use_link_quota,
)
from vehicles.associations import associate_workshop_vehicle
from vehicles.models import PersonalVehicle
from vehicles.queries import customer_vehicle_associations

from .models import User
from .portal_forms import LinkCodeForm, LinkConfirmationForm, PersonalProfileForm, PersonalVehicleForm, VehicleAssociationForm
from .views import RoleRequiredMixin


@method_decorator([never_cache, csrf_protect], name='dispatch')
class PortalAccessMixin(RoleRequiredMixin):
    required_role = User.Role.CUSTOMER
    customer_context = {'customer_workspace': True}
    extra_context = customer_context
    http_method_names = ['get', 'head', 'options']


class PersonalProfileView(PortalAccessMixin, UpdateView):
    form_class = PersonalProfileForm
    template_name = 'accounts/personal_profile.html'
    http_method_names = ['get', 'post', 'head', 'options']
    extra_context = {**PortalAccessMixin.customer_context, 'profile_navigation': True}

    def get_object(self, queryset=None):
        return User.objects.get(pk=self.request.user.pk)

    def form_valid(self, form):
        try:
            with transaction.atomic():
                form.save(commit=False).save(update_fields=form.Meta.fields)
        except IntegrityError as error:
            if not is_unique_conflict(error, constraint='accounts_user_username_key', sqlite_target='accounts_user.username'):
                raise
            form.add_error('username', User._meta.get_field('username').error_messages['unique'])
            return self.form_invalid(form)
        messages.success(self.request, 'Profile updated.')
        return redirect('customer_portal:profile')


class GarageAccessMixin(PortalAccessMixin):
    model = PersonalVehicle
    context_object_name = 'vehicle'
    extra_context = {**PortalAccessMixin.customer_context, 'garage_navigation': True}

    def get_queryset(self):
        return self.request.user.personal_vehicles.all()


class GarageListView(GarageAccessMixin, ListView):
    template_name = 'accounts/garage_list.html'
    context_object_name = 'vehicles'
    paginate_by = 12


class GarageDetailView(GarageAccessMixin, DetailView):
    template_name = 'accounts/garage_detail.html'

    def get_context_data(self, **kwargs):
        associations = customer_vehicle_associations(self.request.user).filter(personal_vehicle=self.object).order_by('workshop__name', 'pk')
        page = Paginator(associations.select_related('workshop', 'workshop_vehicle').only(
            'workshop__name', 'workshop_vehicle__registration_number', 'workshop_vehicle__make', 'workshop_vehicle__model',
        ), 10).get_page(self.request.GET.get('page'))
        return super().get_context_data(association_page=page, **kwargs)


class GarageFormMixin(GarageAccessMixin):
    template_name = 'accounts/garage_form.html'
    form_class = PersonalVehicleForm
    http_method_names = ['get', 'post', 'head', 'options']

    def get_success_url(self):
        messages.success(self.request, self.success_message)
        return reverse('customer_portal:garage_detail', args=[self.object.pk])


class GarageCreateView(GarageFormMixin, CreateView):
    success_message = 'Vehicle added to My Garage.'

    def form_valid(self, form):
        form.instance.owner = self.request.user
        return super().form_valid(form)


class GarageUpdateView(GarageFormMixin, UpdateView):
    success_message = 'Vehicle details updated.'
    extra_context = {**GarageAccessMixin.extra_context, 'editing': True}

    def form_valid(self, form):
        self.object = form.save(commit=False)
        self.object.save(update_fields=[*form.Meta.fields, 'updated_at'])
        return redirect(self.get_success_url())


class GarageAssociateView(GarageAccessMixin, DetailView):
    template_name = 'accounts/garage_associate.html'
    http_method_names = ['get', 'post', 'head', 'options']

    def get_form(self, data=None):
        return VehicleAssociationForm(data, account=self.request.user, personal_vehicle=self.object)

    def get_context_data(self, **kwargs):
        if 'form' not in kwargs:
            kwargs['form'] = self.get_form()
        return super().get_context_data(**kwargs)

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        form = self.get_form(request.POST)
        if form.is_valid():
            try:
                associate_workshop_vehicle(request.user, self.object, form.cleaned_data['workshop_vehicle'].pk)
            except ValidationError as error:
                form.add_error(None, error)
            else:
                messages.success(request, 'Workshop vehicle associated.')
                return redirect('customer_portal:garage_detail', self.object.pk)
        return self.render_to_response(self.get_context_data(form=form))


PENDING_LINK = 'pending_workshop_account_link'


class LinkPageMixin(PortalAccessMixin):
    extra_context = {**PortalAccessMixin.customer_context, 'link_navigation': True}
    http_method_names = ['get', 'post', 'head', 'options']

    def throttled(self):
        if retry_after := use_link_quota(self.request.user, REDEMPTION_LIMIT):
            response = self.render_to_response(self.get_context_data(rate_limited=True), status=429)
            response['Retry-After'] = retry_after
            return response
        return None

    def unavailable(self):
        messages.error(self.request, UNAVAILABLE_MESSAGE)
        return redirect('customer_portal:link')


@method_decorator(sensitive_post_parameters('code'), name='dispatch')
class LinkWorkshopView(LinkPageMixin, TemplateView):
    template_name = 'accounts/link_workshop.html'

    @sensitive_variables('form')
    def post(self, request, *args, **kwargs):
        if response := self.throttled():
            return response
        form = LinkCodeForm(request.POST)
        request.session.pop(PENDING_LINK, None)
        if not form.is_valid():
            return self.unavailable()
        digest = code_digest(form.cleaned_data['code'])
        if link_preview(digest) is None:
            return self.unavailable()
        request.session[PENDING_LINK] = {
            'account_id': request.user.pk, 'digest': digest, 'confirmation': secrets.token_urlsafe(24),
        }
        return redirect('customer_portal:confirm_link')

    def get_context_data(self, **kwargs):
        return super().get_context_data(form=LinkCodeForm(), **kwargs)


@method_decorator(sensitive_post_parameters('confirmation'), name='dispatch')
class ConfirmWorkshopLinkView(LinkPageMixin, TemplateView):
    template_name = 'accounts/link_confirm.html'

    def pending_link(self):
        pending = self.request.session.get(PENDING_LINK)
        if pending and pending['account_id'] == self.request.user.pk:
            return pending
        return None

    def get(self, request, *args, **kwargs):
        pending = self.pending_link()
        if pending is not None and (workshop := link_preview(pending['digest'])) is not None:
            form = LinkConfirmationForm(initial={'confirmation': pending['confirmation']})
            return self.render_to_response(self.get_context_data(workshop=workshop, form=form))
        return self.unavailable()

    def post(self, request, *args, **kwargs):
        if response := self.throttled():
            return response
        pending = self.pending_link()
        form = LinkConfirmationForm(request.POST)
        if pending is None or not form.is_valid() or not secrets.compare_digest(
            pending['confirmation'], form.cleaned_data['confirmation'],
        ):
            return self.unavailable()
        request.session.pop(PENDING_LINK, None)
        try:
            redeem_link_code(request.user, pending['digest'])
        except LinkUnavailable:
            return self.unavailable()
        messages.success(request, 'Workshop record linked to your account.')
        return redirect('customer_portal:dashboard')
