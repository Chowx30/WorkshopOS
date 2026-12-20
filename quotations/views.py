from datetime import timedelta

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_safe, require_POST

from accounts.models import User
from billing.queries import customer_invoices
from billing.services import invoice_preview
from bookings.queries import day_bounds
from job_cards.queries import workshop_jobs
from workspace.access import business_access, owner_workshop, page_context

from .forms import ConfirmForm, ConvertForm, DraftForm, FilterForm, OfflineForm, QuoteLineSet, RejectForm
from .models import Quotation
from .queries import apply_status, customer_quotes, owner_quotes, search_quotes
from .services import convert_quote, create_quote, decide_quote, preview_quote, save_draft, send_quote, withdraw_quote


def _is_customer(request):
    return request.user.role == User.Role.CUSTOMER


def _quotes(request):
    return customer_quotes(request.user) if _is_customer(request) else owner_quotes(owner_workshop(request.user))


def _get(request, pk):
    return get_object_or_404(_quotes(request).select_related('job__workshop', 'job__customer', 'job__vehicle', 'decided_by'), pk=pk)


def _context(request, **data):
    return page_context(request, quotations_navigation=True, **data)


@require_safe
@business_access
def directory(request):
    rows = _quotes(request).select_related('job__customer', 'job__vehicle', 'job__workshop')
    form = FilterForm(request.GET, customer=_is_customer(request))
    if form.is_valid():
        data = form.cleaned_data
        rows = search_quotes(apply_status(rows, data['status']), data['q'])
        date_field = 'sent_at' if _is_customer(request) else 'created_at'
        if data['start']:
            rows = rows.filter(**{f'{date_field}__gte': day_bounds(data['start'])[0]})
        if data['end']:
            rows = rows.filter(**{f'{date_field}__lt': day_bounds(data['end'])[1]})
    else:
        rows = rows.none()
    return render(request, 'quotations/list.html', _context(request, form=form, page_obj=Paginator(rows, 20).get_page(request.GET.get('page'))))


@require_safe
@business_access
def detail(request, pk, printable=False):
    quote = _get(request, pk)
    history = _quotes(request).filter(job=quote.job).select_related('decided_by').order_by('-revision')
    linked_invoice = None
    if _is_customer(request):
        linked_invoice = customer_invoices(request.user).filter(quotation=quote).first()
    elif hasattr(quote.job, 'invoice'):
        linked_invoice = quote.job.invoice
    return render(request, 'quotations/print.html' if printable else 'quotations/detail.html', _context(
        request, quote=quote, preview=preview_quote(quote), history=history, linked_invoice=linked_invoice,
    ))


@require_POST
@business_access(owner=True)
def create(request, job_id):
    job = get_object_or_404(workshop_jobs(owner_workshop(request.user)), pk=job_id)
    if request.POST.keys() - {'csrfmiddlewaretoken'}:
        return render(request, 'quotations/error.html', _context(request, job=job, error='Submit only the displayed fields.'), status=400)
    try:
        quote, _ = create_quote(request.user, job.pk)
    except ValidationError as error:
        messages.error(request, ' '.join(error.messages))
        return redirect(f'{job_url(job)}?tab=quotation')
    return redirect('quotations:detail', pk=quote.pk)


def job_url(job):
    from django.urls import reverse
    return reverse('job_cards:detail', args=[job.pk])


@require_http_methods(['GET', 'HEAD', 'POST'])
@business_access(owner=True)
def edit(request, pk):
    quote = _get(request, pk)
    if quote.status != Quotation.Status.DRAFT:
        return redirect('quotations:detail', pk=pk)
    preview = preview_quote(quote)
    data = request.POST if request.method == 'POST' else None
    fields = ('discount', 'validity_days', 'remarks', 'terms')
    form = DraftForm(data, initial={'token': preview['revision_token'], **{field: getattr(quote, field) for field in fields}})
    initial = [{name: getattr(line, name) for name in ('kind', 'description', 'quantity', 'unit_price', 'item_id')} for line in preview['lines']]
    lines = QuoteLineSet(data, initial=initial, form_kwargs={'workshop': quote.job.workshop})
    if data is not None and form.is_valid() and lines.is_valid():
        allowed = {'csrfmiddlewaretoken', *form.fields}
        allowed.update(field.html_name for field in lines.management_form)
        allowed.update(field.html_name for line in lines for field in line)
        if data.keys() - allowed:
            form.add_error(None, 'Submit only the displayed fields.')
        else:
            charges = [{**{key: value for key, value in row.items() if key not in ('DELETE', 'item_id')},
                        'item_id': row['item_id'].pk if row.get('item_id') else None}
                       for row in lines.cleaned_data if row and not row.get('DELETE')]
            try:
                save_draft(request.user, quote.job_id, quote.pk, charges=charges, **form.cleaned_data)
            except ValidationError as error:
                form.add_error(None, error.messages)
            else:
                return redirect('quotations:detail', pk=pk)
    return render(request, 'quotations/edit.html', _context(request, quote=quote, form=form, charges=lines),
                  status=400 if data is not None else 200)


ACTIONS = {
    'send': ('Send quotation', ConfirmForm), 'withdraw': ('Withdraw quotation', ConfirmForm),
    'revise': ('Create revised quotation', ConfirmForm), 'convert': ('Reconcile invoice draft', ConvertForm),
    'approve': ('Approve quotation', ConfirmForm), 'reject': ('Reject quotation', RejectForm),
    'offline': ('Record verified offline decision', OfflineForm),
}


@require_http_methods(['GET', 'HEAD', 'POST'])
@business_access
def action(request, pk, operation):
    if operation not in ACTIONS or _is_customer(request) != (operation in ('approve', 'reject')):
        raise Http404
    quote = _get(request, pk)
    title, form_class = ACTIONS[operation]
    preview = preview_quote(quote)
    initial = {'token': preview['revision_token']}
    invoice = getattr(quote.job, 'invoice', None) if operation == 'convert' else None
    if invoice and not invoice.is_issued:
        initial['invoice_token'] = invoice_preview(invoice)['revision']
    form = form_class(request.POST if request.method == 'POST' else None, initial=initial)
    if request.method == 'POST' and form.is_valid():
        cleaned = form.cleaned_data
        args = request.user, quote.job_id, pk
        try:
            match operation:
                case 'send':
                    quote = send_quote(*args, token=cleaned['token'])
                case 'withdraw':
                    quote = withdraw_quote(*args, token=cleaned['token'])
                case 'revise':
                    if cleaned['token'] != preview['revision_token']:
                        raise ValidationError('Review the latest quotation before creating a revision.')
                    quote, _ = create_quote(request.user, quote.job_id, previous_id=pk, token=cleaned['token'])
                case 'convert':
                    invoice, _ = convert_quote(*args, token=cleaned['token'], invoice_token=cleaned['invoice_token'])
                    messages.success(request, 'Review the draft invoice before issuing it.')
                    return redirect('billing:detail', pk=invoice.pk)
                case _:
                    source = cleaned['source'] if operation == 'offline' else Quotation.Source.PORTAL
                    decisions = {'approve': Quotation.Status.APPROVED, 'reject': Quotation.Status.REJECTED}
                    decision = cleaned['decision'] if operation == 'offline' else decisions[operation]
                    quote = decide_quote(*args, token=cleaned['token'], source=source, decision=decision, reason=cleaned.get('reason', ''))
        except ValidationError as error:
            form.add_error(None, error.messages)
        else:
            messages.success(request, 'Quotation updated.')
            return redirect('quotations:edit' if operation == 'revise' else 'quotations:detail', pk=quote.pk)
    return render(request, 'quotations/action.html', _context(request, quote=quote, title=title, preview=preview, form=form),
                  status=400 if request.method == 'POST' else 200)
