from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import OperationalError
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect
from django.views.generic import DetailView, FormView, ListView

from accounts.portal import PortalAccessMixin
from customers.models import WorkshopCustomer
from job_cards.queries import workshop_jobs
from workshops.discovery import discoverable_workshops
from workshops.operating_hours import WORKSHOP_TIME_ZONE, is_workshop_open, weekly_operating_hours
from workshops.views import WorkshopOwnerAccessMixin

from .conversion import conversion_options, convert_booking
from .forms import BookingForm, BookingSearchForm, CancellationForm, ConfirmationForm, ConversionForm, RejectionForm, WorkshopBookingSearchForm
from .models import ServiceBooking
from .queries import appointments_on, booking_counts, customer_bookings, filter_bookings, workshop_bookings
from .services import Status, TRANSITIONS, appointment_in_dhaka, cancel_booking, create_booking, decide_booking


def retryable_write_error(error):
    cause = error.__cause__
    return getattr(cause, 'sqlstate', None) in {'40001', '40P01', '55P03'} or getattr(cause, 'sqlite_errorname', '').startswith(('SQLITE_BUSY', 'SQLITE_LOCKED'))


class BookingWindowMixin:
    def get_context_data(self, **kwargs):
        return super().get_context_data(booking_now=timezone.now(), booking_timezone=WORKSHOP_TIME_ZONE, **kwargs)


class BookingCreateView(PortalAccessMixin, BookingWindowMixin, FormView):
    template_name = 'bookings/request.html'
    form_class = BookingForm
    extra_context = {**PortalAccessMixin.customer_context, 'bookings_navigation': True}
    http_method_names = ['get', 'head', 'post', 'options']

    def get_form_kwargs(self):
        self.workshop = get_object_or_404(discoverable_workshops(), pk=self.kwargs['pk'])
        return {**super().get_form_kwargs(), 'workshop': self.workshop, 'customer': self.request.user}

    def get_initial(self):
        user = self.request.user
        saved_contact = WorkshopCustomer.objects.filter(workshop=self.workshop, account=user).values('phone')[:2]
        contacts = list(saved_contact)
        return {
            'contact_name': user.get_full_name(), 'contact_email': user.email,
            'contact_phone': contacts[0]['phone'] if len(contacts) == 1 else '',
            'service': self.request.GET.get('service', ''),
        }

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        form = context['form']
        schedule = weekly_operating_hours(self.workshop)
        return {**context, 'workshop': self.workshop, 'services': list(form.fields['service'].queryset),
                'has_vehicles': form.fields['personal_vehicle'].queryset.exists(),
                'configured_hours': is_workshop_open(schedule) is not None,
                'service_choice': str(form['service'].value() or '')}

    def form_valid(self, form):
        data = form.cleaned_data
        try:
            booking = create_booking(
                self.request.user, workshop_id=self.workshop.pk, service_id=data['service'].pk,
                vehicle_id=data['personal_vehicle'].pk, appointment_at=appointment_in_dhaka(data['appointment_date'], data['appointment_time']),
                **{key: data[key] for key in ('submission_token', 'contact_name', 'contact_phone', 'contact_email', 'complaint')},
            )
        except ValidationError as error:
            form.add_error(None, error.messages)
            return self.form_invalid(form)
        except OperationalError as error:
            if not retryable_write_error(error):
                raise
            form.add_error(None, 'Another request is being saved. Try again in a moment.')
            return self.form_invalid(form)
        messages.success(self.request, f'Booking {booking.reference} submitted.')
        return redirect('customer_portal:booking_detail', booking.pk)


class CustomerBookingAccess(PortalAccessMixin, BookingWindowMixin):
    extra_context = {**PortalAccessMixin.customer_context, 'bookings_navigation': True}

    def get_queryset(self):
        return customer_bookings(self.request.user).select_related('workshop', 'personal_vehicle')


@method_decorator(csrf_protect, name='dispatch')
class WorkshopBookingAccess(WorkshopOwnerAccessMixin, BookingWindowMixin):
    extra_context = {'bookings_navigation': True, 'owner_view': True}
    http_method_names = ['get', 'head', 'options']

    def get_queryset(self):
        return workshop_bookings(self.workshop).select_related('workshop', 'personal_vehicle')


class BookingListMixin:
    template_name = 'bookings/booking_list.html'
    context_object_name = 'bookings'
    paginate_by = 12
    filter_class = BookingSearchForm

    def get_queryset(self):
        self.directory = super().get_queryset()
        self.filter_form = self.filter_class(self.request.GET)
        self.now = timezone.now()
        if not self.filter_form.is_valid():
            return self.directory.none()
        return filter_bookings(self.directory, self.filter_form.cleaned_data, self.now)

    def get_context_data(self, **kwargs):
        return super().get_context_data(filter_form=self.filter_form, summary=booking_counts(self.directory, self.now), **kwargs)


class CustomerBookingListView(BookingListMixin, CustomerBookingAccess, ListView):
    pass


class WorkshopBookingListView(BookingListMixin, WorkshopBookingAccess, ListView):
    filter_class = WorkshopBookingSearchForm

    def get_context_data(self, **kwargs):
        included_day = self.filter_form.cleaned_data.get('date') or timezone.localdate(self.now, WORKSHOP_TIME_ZONE)
        daily = Paginator(appointments_on(self.directory, included_day), 10).get_page(self.request.GET.get('daily_page'))
        return super().get_context_data(daily=daily, included_day=included_day, **kwargs)


class BookingDetailMixin:
    template_name = 'bookings/booking_detail.html'
    context_object_name = 'booking'


class CustomerBookingDetailView(BookingDetailMixin, CustomerBookingAccess, DetailView):
    pass


class WorkshopBookingDetailView(BookingDetailMixin, WorkshopBookingAccess, DetailView):
    def get_context_data(self, **kwargs):
        booking = self.object
        day = timezone.localdate(booking.appointment_at, WORKSHOP_TIME_ZONE)
        other_appointments = appointments_on(self.get_queryset().exclude(pk=booking.pk), day)[:10]
        job = workshop_jobs(self.workshop).filter(pk=booking.job_card_id, customer__account_id=booking.customer_id).first() if booking.job_card_id else None
        return super().get_context_data(other_appointments=other_appointments, appointment_day=day, resulting_job=job, **kwargs)


class BookingActionMixin(DetailView):
    template_name = 'bookings/booking_action.html'
    context_object_name = 'booking'
    http_method_names = ['get', 'head', 'post', 'options']
    action = 'cancel'
    owner_action = False
    titles = {'accept': 'Accept Booking', 'reject': 'Reject Booking', 'cancel': 'Cancel Booking', 'convert': 'Convert to Job Card'}
    targets = {'accept': Status.ACCEPTED, 'reject': Status.REJECTED, 'cancel': Status.CANCELLED, 'convert': Status.CONVERTED}

    def available(self):
        return self.targets[self.action] in TRANSITIONS.get(self.object.status, ()) and (
            self.owner_action or self.object.appointment_at > timezone.now()
        )

    def action_form(self, data):
        if self.action == 'convert':
            return ConversionForm(data, options=self.conversion)
        return {'accept': ConfirmationForm, 'reject': RejectionForm, 'cancel': CancellationForm}[self.action](data)

    def show_action(self, data=None):
        blocked = ''
        form = None
        self.conversion = None
        if not self.available():
            blocked = 'This action is unavailable for the current booking status or appointment time.'
        else:
            try:
                if self.action == 'convert':
                    self.conversion = conversion_options(self.object)
                form = self.action_form(data)
            except ValidationError as error:
                blocked = ' '.join(error.messages)
        if form is not None and data is not None and form.is_valid():
            try:
                return self.apply_action(form.cleaned_data)
            except ValidationError as error:
                form.add_error(None, error.messages)
            except OperationalError as error:
                if not retryable_write_error(error):
                    raise
                form.add_error(None, 'Another request is being saved. Review the booking and retry.')
        elif self.action == 'convert' and data is not None and self.get_queryset().filter(pk=self.object.pk, status=Status.CONVERTED).exists():
            return self.converted_response()
        return self.render_to_response(self.get_context_data(
            form=form, action=self.action, action_title=self.titles[self.action], conversion=self.conversion,
            blocked=blocked,
        ), status=409 if blocked and data is not None else 200)

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        return self.show_action()

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        if self.action == 'convert' and self.object.status == Status.CONVERTED:
            return self.converted_response()
        return self.show_action(request.POST)

    def converted_response(self):
        try:
            return self.apply_action({})
        except ValidationError as error:
            messages.error(self.request, ' '.join(error.messages))
            return redirect('workshops:booking_detail', self.object.pk)

    def apply_action(self, data):
        actor = self.request.user
        if self.action == 'convert':
            job, created = convert_booking(actor, self.object.pk, customer_choice=data.get('customer', ''),
                                           vehicle_choice=data.get('vehicle', ''), separate_records=data.get('separate_records', False))
            messages.success(self.request, f'{job.reference} created.' if created else f'This booking is already linked to {job.reference}.')
            return redirect('job_cards:detail', job.pk)
        if self.action == 'cancel':
            cancel_booking(actor, self.object.pk, as_customer=not self.owner_action, reason=data['reason'])
        else:
            decide_booking(actor, self.object.pk, self.targets[self.action], data.get('reason', ''))
        messages.success(self.request, f'Booking {self.targets[self.action].label.lower()}.')
        return redirect('workshops:booking_detail' if self.owner_action else 'customer_portal:booking_detail', self.object.pk)


class CustomerBookingCancelView(CustomerBookingAccess, BookingActionMixin):
    http_method_names = BookingActionMixin.http_method_names


class WorkshopBookingActionView(WorkshopBookingAccess, BookingActionMixin):
    http_method_names = BookingActionMixin.http_method_names
    owner_action = True
