import csv
from datetime import timedelta

from django.contrib import messages
from django.contrib.messages.views import SuccessMessageMixin
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Q
from django.http import HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils import timezone
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.generic import CreateView, DetailView, ListView, UpdateView

from accounts.models import User
from accounts.views import RoleRequiredMixin
from job_cards.models import JobStockMovement
from job_cards.queries import workshop_jobs
from workshops.models import Workshop

from .csv_utils import safe_csv_text
from .forms import InventoryFilterForm, InventoryItemForm
from .models import InventoryItem
from .queries import filter_inventory, inventory_summary, lock_inventory_rows
from .validation import DUPLICATE_PART_NUMBER, is_part_number_conflict


class ConfiguredWorkshopMixin:
    def dispatch(self, request, *args, **kwargs):
        if request.method.lower() not in self.http_method_names:
            return super().dispatch(request, *args, **kwargs)
        try:
            # Role checks run first; submitted workshop IDs never select inventory.
            self.workshop = request.user.workshop
        except Workshop.DoesNotExist:
            return render(request, 'inventory/workshop_not_configured.html', {'inventory_navigation': True}, status=404 if 'pk' in kwargs else 200)
        return super().dispatch(request, *args, **kwargs)


@method_decorator(never_cache, name='dispatch')
class InventoryAccessMixin(RoleRequiredMixin, ConfiguredWorkshopMixin):
    required_role = User.Role.WORKSHOP_ADMIN
    model = InventoryItem
    context_object_name = 'item'
    extra_context = {'inventory_navigation': True}

    def get_queryset(self):
        # Every item lookup starts inside the authenticated administrator's workshop.
        return InventoryItem.objects.filter(workshop=self.workshop)


class InventoryFilterMixin:
    def filtered_inventory(self, queryset):
        self.filter_form = InventoryFilterForm(self.request.GET, queryset=queryset)
        if not self.filter_form.is_valid():
            return queryset.none()
        return filter_inventory(queryset, self.filter_form.cleaned_data)


class InventoryListView(InventoryAccessMixin, InventoryFilterMixin, ListView):
    template_name = 'inventory/inventory_list.html'
    context_object_name = 'items'
    paginate_by = 10
    http_method_names = ['get', 'head', 'options']

    def get_queryset(self):
        queryset = super().get_queryset()
        # Overview cards describe the entire workshop, independent of the current filters.
        self.summary = inventory_summary(queryset)
        # Tab badges count real items in this workshop, including the seven-day recent window.
        self.stock_counts = queryset.aggregate(
            in_stock=Count('pk', filter=Q(quantity__gt=F('reorder_level'))),
            out_of_stock=Count('pk', filter=Q(quantity=0)),
            recently_added=Count('pk', filter=Q(created_at__gte=timezone.now() - timedelta(days=7))),
        )
        return self.filtered_inventory(queryset)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(filter_form=self.filter_form, summary=self.summary, filters=self.filter_form.cleaned_data, stock_counts=self.stock_counts)
        # Keep long inventories usable without rendering a link for every page.
        context['page_links'] = list(context['paginator'].get_elided_page_range(context['page_obj'].number, on_each_side=1, on_ends=1))
        return context


class InventoryFormMixin(SuccessMessageMixin):
    template_name = 'inventory/inventory_form.html'
    form_class = InventoryItemForm
    http_method_names = ['get', 'post', 'head', 'options']

    def form_valid(self, form):
        try:
            # Include the server-owned workshop when checking part-number uniqueness.
            form.instance.full_clean()
        except ValidationError as error:
            form.add_error(None, error.messages)
            return self.form_invalid(form)
        try:
            with transaction.atomic():
                return super().form_valid(form)
        except IntegrityError as error:
            if not is_part_number_conflict(error):
                raise
            form.add_error('part_number', DUPLICATE_PART_NUMBER)
            return self.form_invalid(form)

    def form_invalid(self, form):
        messages.error(self.request, 'Please correct the errors below.')
        return super().form_invalid(form)

    def get_success_url(self):
        return reverse('inventory:list')


@method_decorator(csrf_protect, name='dispatch')
class InventoryCreateView(InventoryAccessMixin, InventoryFormMixin, CreateView):
    success_message = 'Inventory item added successfully.'

    def form_valid(self, form):
        form.instance.workshop = self.workshop
        return super().form_valid(form)


@method_decorator(csrf_protect, name='dispatch')
class InventoryUpdateView(InventoryAccessMixin, InventoryFormMixin, UpdateView):
    success_message = 'Inventory item updated successfully.'

    def post(self, request, *args, **kwargs):
        with transaction.atomic():
            return super().post(request, *args, **kwargs)

    def get_queryset(self):
        queryset = super().get_queryset()
        if self.request.method == 'POST':
            # Use the same row lock as confirmed stock adjustments.
            queryset = lock_inventory_rows(queryset)
        return queryset


class InventoryExportView(InventoryAccessMixin, InventoryFilterMixin, View):
    http_method_names = ['get', 'head', 'options']

    def get(self, request, *args, **kwargs):
        queryset = self.filtered_inventory(self.get_queryset())
        if self.filter_form.errors:
            return HttpResponse('Correct the inventory filters before exporting.', status=400, content_type='text/plain')
        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = 'attachment; filename="inventory.csv"'
        writer = csv.writer(response)
        writer.writerow(['Part Name', 'Part Number', 'Category', 'Brand', 'Quantity', 'Reorder Level', 'Unit Price', 'Total Value', 'Storage Location', 'Stock Status'])
        # Export all matching records, not only the currently visible page.
        for item in queryset.iterator():
            writer.writerow([
                safe_csv_text(item.part_name), safe_csv_text(item.part_number), safe_csv_text(item.category),
                safe_csv_text(item.brand), item.quantity, item.reorder_level, f'{item.unit_price:.2f}',
                f'{item.total_value:.2f}', safe_csv_text(item.storage_location), item.stock_status,
            ])
        return response


class InventoryJobHistoryView(InventoryAccessMixin, DetailView):
    template_name = 'inventory/job_history.html'
    http_method_names = ['get', 'head', 'options']

    def get_context_data(self, **kwargs):
        movements = JobStockMovement.objects.filter(
            usage__item=self.object, usage__job__in=workshop_jobs(self.workshop),
        ).select_related('usage__job', 'actor')
        page = Paginator(movements, 20).get_page(self.request.GET.get('page'))
        return super().get_context_data(page_obj=page, **kwargs)
