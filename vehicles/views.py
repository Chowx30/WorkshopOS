from django.contrib import messages
from django.contrib.messages.views import SuccessMessageMixin
from django.http import Http404
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect
from django.views.generic import CreateView, DetailView

from django.shortcuts import get_object_or_404
from customers.models import WorkshopCustomer

from .access import WorkshopAdminMixin
from .forms import VehicleForm
from .models import Vehicle


@method_decorator(csrf_protect, name='dispatch')
class VehicleCreateView(WorkshopAdminMixin, SuccessMessageMixin, CreateView):
    model = Vehicle
    form_class = VehicleForm
    template_name = 'vehicles/vehicle_form.html'
    http_method_names = ['get', 'post', 'head', 'options']
    success_message = 'Vehicle registered successfully.'

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), 'workshop': self.workshop}

    def get_initial(self):
        initial = super().get_initial()
        customer_id = self.request.GET.get('customer')
        if customer_id:
            # A preselected customer must also belong to the current workshop.
            if not customer_id.isascii() or not customer_id.isdecimal() or not 0 < int(customer_id) <= 9223372036854775807:
                raise Http404
            initial['customer'] = get_object_or_404(WorkshopCustomer, pk=customer_id, workshop=self.workshop)
        return initial

    def form_invalid(self, form):
        messages.error(self.request, 'Please correct the errors below.')
        return super().form_invalid(form)

    def get_success_url(self):
        return reverse('job_cards:add') + f'?customer={self.object.customer_id}&vehicle={self.object.pk}'


class VehicleDetailView(WorkshopAdminMixin, DetailView):
    model = Vehicle
    context_object_name = 'vehicle'
    template_name = 'vehicles/vehicle_detail.html'
    http_method_names = ['get', 'head', 'options']

    def get_queryset(self):
        return super().get_queryset().filter(customer__workshop=self.workshop).select_related('customer')
