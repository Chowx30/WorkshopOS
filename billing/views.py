from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Prefetch
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect
from django.views.generic import DetailView, ListView, View

from accounts.portal import PortalAccessMixin
from job_cards.queries import workshop_jobs
from vehicles.access import WorkshopAdminMixin

from .forms import ChargeFormSet, InvoiceDiscountForm, InvoiceFilterForm, IssueInvoiceForm, PaymentForm
from .models import Invoice, Payment
from .queries import customer_invoices, filter_invoices, finance_summary, with_payment_total, workshop_invoices
from .services import create_invoice, invoice_preview, issue_invoice, record_payment, save_invoice_draft


@method_decorator(csrf_protect, name='dispatch')
class InvoiceAccess(WorkshopAdminMixin):
    extra_context = {'invoices_navigation': True}
    model = Invoice
    http_method_names = ['get', 'head', 'options']

    def get_queryset(self):
        return workshop_invoices(self.workshop).select_related('job__workshop', 'job__customer', 'job__vehicle')


class InvoiceListView(InvoiceAccess, ListView):
    template_name = 'billing/list.html'
    context_object_name = 'invoices'
    paginate_by = 20

    def get_queryset(self):
        queryset = with_payment_total(super().get_queryset()).order_by('-created_at', '-pk')
        self.filters = InvoiceFilterForm(self.request.GET)
        return filter_invoices(queryset, self.filters.cleaned_data) if self.filters.is_valid() else queryset.none()

    def get_context_data(self, **kwargs):
        return super().get_context_data(summary=finance_summary(workshop_invoices(self.workshop)), filter_form=self.filters, **kwargs)


class InvoiceDocumentView(DetailView):
    context_object_name = 'invoice'
    template_name = 'billing/detail.html'
    print_view = False

    def get_object(self, queryset=None):
        queryset = self.get_queryset() if queryset is None else queryset
        queryset = queryset.prefetch_related(Prefetch('payments', queryset=Payment.objects.select_related('recorded_by')))
        if self.print_view:
            queryset = queryset.filter(issued_at__isnull=False)
        return super().get_object(queryset)

    def get_template_names(self):
        return ['billing/print.html'] if self.print_view else super().get_template_names()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(preview=invoice_preview(self.object), **kwargs)
        if not self.object.is_issued:
            from quotations.queries import latest_sent
            from quotations.services import compare_invoice_quote
            quote = latest_sent(self.object.job)
            if quote:
                context['reconciliation_quote'] = quote
                if quote.status == 'approved':
                    context['quotation_differences'], context['quotation_overages'] = compare_invoice_quote(
                        quote, context['preview']['lines'], context['preview']['total'],
                    )
            context['issue_form'] = IssueInvoiceForm(initial={'revision': context['preview']['revision']})
        if self.object.is_issued and not self.print_view and not context.get('customer_workspace') and self.object.outstanding > 0:
            context['payment_form'] = PaymentForm(initial={'amount': self.object.outstanding})
        return context


class InvoiceDetailView(InvoiceAccess, InvoiceDocumentView):
    pass


class CreateInvoiceView(InvoiceAccess, View):
    http_method_names = ['post', 'options']

    def post(self, request, pk):
        job = get_object_or_404(workshop_jobs(self.workshop), pk=pk)
        if request.POST.keys() - {'csrfmiddlewaretoken'}:
            return render(request, 'billing/action_error.html', {'action_error': 'Submit only the fields shown on this form.', 'job': job}, status=400)
        invoice, created = create_invoice(request.user, job.pk)
        if created:
            messages.success(request, 'Draft invoice created.')
        return redirect('billing:detail', pk=invoice.pk)


class InvoiceEditView(InvoiceAccess, DetailView):
    http_method_names = ['get', 'post', 'head', 'options']
    template_name = 'billing/edit.html'
    context_object_name = 'invoice'

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        if self.object.is_issued:
            return redirect('billing:detail', pk=self.object.pk)
        initial = list(self.object.lines.exclude(kind='part').values('kind', 'description', 'quantity', 'unit_price'))
        preview = invoice_preview(self.object)
        form = InvoiceDiscountForm(initial={'discount': self.object.discount, 'revision': preview['revision']})
        return self.render_to_response(self.get_context_data(form=form, charges=ChargeFormSet(initial=initial), preview=preview))

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        form, charges = InvoiceDiscountForm(request.POST), ChargeFormSet(request.POST)
        preview = invoice_preview(self.object)
        valid_form, valid_charges = form.is_valid(), charges.is_valid()
        if valid_form and valid_charges:
            allowed = {'csrfmiddlewaretoken', *form.fields, *(field.html_name for field in charges.management_form)}
            allowed.update(field.html_name for charge in charges for field in charge)
            if request.POST.keys() - allowed:
                form.add_error(None, 'Submit only the fields shown on this form.')
            else:
                try:
                    save_invoice_draft(
                        request.user, self.object.job_id,
                        charges=[{k: v for k, v in row.items() if k != 'DELETE'} for row in charges.cleaned_data if row and not row.get('DELETE')],
                        **form.cleaned_data,
                    )
                except ValidationError as error:
                    form.add_error(None, error)
                else:
                    messages.success(request, 'Draft invoice saved.')
                    return redirect('billing:detail', pk=self.object.pk)
        return self.render_to_response(self.get_context_data(form=form, charges=charges, preview=preview), status=400)


class InvoiceActionView(InvoiceAccess, InvoiceDocumentView):
    http_method_names = ['post', 'options']
    form_class = None
    context_form_name = None

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        form = self.form_class(request.POST)
        if form.is_valid():
            try:
                self.perform(request.user, self.object.job_id, **form.cleaned_data)
            except ValidationError as error:
                form.add_error(None, error)
            else:
                messages.success(request, self.success_message)
                return redirect('billing:detail', pk=self.object.pk)
        context = self.get_context_data()
        context[self.context_form_name] = form
        if self.context_form_name == 'issue_form':
            # The owner can review the refreshed document and explicitly submit the new revision.
            context['issue_errors'] = form.errors
            context['issue_form'] = IssueInvoiceForm(initial={'revision': context['preview']['revision']})
        return self.render_to_response(context, status=400)


class InvoiceIssueView(InvoiceActionView):
    form_class = IssueInvoiceForm
    context_form_name = 'issue_form'
    perform = staticmethod(issue_invoice)
    success_message = 'Invoice issued.'


class PaymentCreateView(InvoiceActionView):
    form_class = PaymentForm
    context_form_name = 'payment_form'
    perform = staticmethod(record_payment)
    success_message = 'Payment recorded.'


class CustomerInvoiceAccess(PortalAccessMixin):
    extra_context = {**PortalAccessMixin.customer_context, 'invoices_navigation': True}

    def get_queryset(self):
        return customer_invoices(self.request.user).select_related('job__workshop', 'job__vehicle', 'job__customer')


class CustomerInvoiceListView(CustomerInvoiceAccess, ListView):
    template_name = 'billing/customer_list.html'
    context_object_name = 'invoices'
    paginate_by = 20

    def get_queryset(self):
        return with_payment_total(super().get_queryset()).order_by('-issued_at', '-pk')


class CustomerInvoiceDetailView(CustomerInvoiceAccess, InvoiceDocumentView):
    pass
