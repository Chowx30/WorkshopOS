from datetime import time, timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from customers.models import WorkshopCustomer
from job_cards.models import JobCard
from vehicles.associations import associate_workshop_vehicle
from vehicles.models import PersonalVehicle, PersonalVehicleAssociation, Vehicle
from workshops.models import Workshop, WorkshopService
from workshops.operating_hours import WEEKDAYS, WORKSHOP_TIME_ZONE, save_weekly_operating_hours

from .conversion import convert_booking
from .models import ServiceBooking
from .services import Status, appointment_in_dhaka, create_booking, decide_booking


class BookingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.customer = User.objects.create_user(username='booking-customer', first_name='Taylor', last_name='Example', email='taylor@example.com')
        cls.other_customer = User.objects.create_user(username='other-booking-customer')
        cls.owner = User.objects.create_user(username='booking-owner', role=User.Role.WORKSHOP_ADMIN)
        cls.other_owner = User.objects.create_user(username='other-booking-owner', role=User.Role.WORKSHOP_ADMIN)
        cls.workshop = cls.make_workshop(cls.owner, 'Orchard Demo Garage')
        cls.other_workshop = cls.make_workshop(cls.other_owner, 'Other Demo Garage')
        cls.service = cls.make_service(cls.workshop)
        cls.other_service = cls.make_service(cls.other_workshop)
        cls.vehicle = cls.make_vehicle(cls.customer, 'DEMO-01')
        cls.other_vehicle = cls.make_vehicle(cls.other_customer, 'OTHER-02')

    @classmethod
    def make_workshop(cls, owner, name):
        workshop = Workshop.objects.create(owner=owner, name=name, is_discoverable=True, latitude=0, longitude=0)
        save_weekly_operating_hours(workshop, cls.schedule())
        return workshop

    @staticmethod
    def schedule(closed=None, close=time(18)):
        return {day: {'is_closed': day == closed, 'opens_at': None if day == closed else time(9),
                      'closes_at': None if day == closed else close} for day in WEEKDAYS}

    @staticmethod
    def make_service(workshop):
        return WorkshopService.objects.create(workshop=workshop, name='Fictional brake inspection', category='brakes',
                                              pricing_type='fixed', base_price=Decimal('875.50'), duration_minutes=45)

    @staticmethod
    def make_vehicle(customer, registration):
        return PersonalVehicle.objects.create(owner=customer, registration_number=registration, make='Honda', model='Civic', year=2021, color='Blue')

    def setUp(self):
        self.client.force_login(self.customer)
        self.staff = Client()
        self.staff.force_login(self.owner)
        self.day = timezone.localdate(timezone=WORKSHOP_TIME_ZONE) + timedelta(days=2)
        self.request_url = reverse('customer_portal:book_workshop', args=[self.workshop.pk])

    def data(self, **changes):
        return {'service': self.service.pk, 'personal_vehicle': self.vehicle.pk, 'contact_name': 'Taylor Example',
                'contact_phone': '01700000000', 'contact_email': 'booking@example.com', 'appointment_date': self.day.isoformat(),
                'appointment_time': '09:00', 'complaint': 'Check the fictional brake noise.', 'submission_token': uuid4(), **changes}

    def create(self, **changes):
        return create_booking(self.customer, **{
            'workshop_id': self.workshop.pk, 'service_id': self.service.pk, 'vehicle_id': self.vehicle.pk,
            'appointment_at': appointment_in_dhaka(self.day, time(9)), 'contact_name': 'Taylor Example',
            'contact_phone': '01700000000', 'contact_email': 'booking@example.com', 'complaint': 'Fictional brake noise.',
            'submission_token': uuid4(), **changes,
        })

    def owner_url(self, booking, action='detail'):
        return reverse(f'workshops:booking_{action}', args=[booking.pk])

    def customer_url(self, booking, action='detail'):
        return reverse(f'customer_portal:booking_{action}', args=[booking.pk])

    def accept(self, booking):
        return decide_booking(self.owner, booking.pk, Status.ACCEPTED)

    def linked(self, account=None, **changes):
        return WorkshopCustomer.objects.create(**{
            'workshop': self.workshop, 'account': self.customer if account is None else account,
            'full_name': 'Taylor Linked', 'phone': '01700000000', **changes,
        })

    def test_first_time_customer_books_with_prefill_and_quote_snapshot(self):
        workshop = self.client.get(reverse('customer_portal:workshop_detail', args=[self.workshop.pk]))
        self.assertContains(workshop, f'{self.request_url}?service={self.service.pk}')
        response = self.client.get(self.request_url, {'service': self.service.pk})
        self.assertEqual(response.context['form'].initial['contact_name'], 'Taylor Example')
        self.assertEqual(response.context['form'].initial['contact_email'], 'taylor@example.com')
        self.assertContains(response, '875.50')
        response = self.client.post(self.request_url, self.data())
        booking = ServiceBooking.objects.get()
        self.assertRedirects(response, self.customer_url(booking))
        self.assertRegex(booking.reference, r'^BK-[A-F0-9]{16}$')
        self.assertEqual(booking.status, Status.PENDING)
        self.assertEqual(booking.customer, self.customer)
        self.assertEqual(booking.appointment_at.hour, 3)
        self.assertEqual(booking.appointment_end - booking.appointment_at, timedelta(minutes=45))
        self.assertEqual(booking.base_price, Decimal('875.50'))
        self.assertContains(self.client.get(self.customer_url(booking)), booking.reference)
        self.assertEqual(WorkshopCustomer.objects.count(), 0)
        self.assertEqual(JobCard.objects.count(), 0)

    def test_booking_directory_rejects_unrepresentable_business_dates(self):
        for value in ('0001-01-01', '9999-12-31'):
            response = self.staff.get(reverse('workshops:bookings'), {'date': value})
            self.assertContains(response, 'supported calendar range')

    def test_returning_customer_prefill_and_empty_garage_action(self):
        self.linked()
        self.assertEqual(self.client.get(self.request_url).context['form'].initial['contact_phone'], '01700000000')
        self.assertEqual(self.client.post(self.request_url, self.data()).status_code, 302)
        empty = User.objects.create_user(username='without-a-garage')
        self.client.force_login(empty)
        self.assertContains(self.client.get(self.request_url), reverse('customer_portal:garage_add'))
        self.assertContains(self.client.post(self.request_url, self.data()), 'Add Vehicle')
        self.assertEqual(ServiceBooking.objects.count(), 1)

    def test_forged_prices_ownership_status_and_unrelated_selections_are_rejected(self):
        for data, field in (({'base_price': '0'}, '__all__'), ({'customer_id': self.other_customer.pk}, '__all__'),
                            ({'status': 'accepted'}, '__all__'), ({'appointment_at': '2000-01-01'}, '__all__'),
                            ({'workshop_id': self.other_workshop.pk}, '__all__'), ({'contact_phone': 'bad'}, 'contact_phone'),
                            ({'personal_vehicle': self.other_vehicle.pk}, 'personal_vehicle'), ({'service': self.other_service.pk}, 'service')):
            with self.subTest(data=data):
                self.assertIn(field, self.client.post(self.request_url, self.data(**data)).context['form'].errors)
        self.assertFalse(ServiceBooking.objects.exists())

    def test_workshop_publication_and_service_status_only_gate_new_requests(self):
        booking = self.create()
        for field in ('is_active', 'is_discoverable'):
            Workshop.objects.filter(pk=self.workshop.pk).update(**{field: False})
            self.assertEqual(self.client.get(self.request_url).status_code, 404)
            self.assertEqual(self.client.post(self.request_url, self.data()).status_code, 404)
            self.assertContains(self.client.get(self.customer_url(booking)), booking.reference)
            Workshop.objects.filter(pk=self.workshop.pk).update(**{field: True})
        WorkshopService.objects.filter(pk=self.service.pk).update(is_active=False)
        self.assertContains(self.client.get(self.request_url), 'No active services')
        self.assertIn('service', self.client.post(self.request_url, self.data()).context['form'].errors)
        self.assertContains(self.client.get(self.customer_url(booking)), booking.service_name)

    def test_past_closed_and_unconfigured_schedules_reject_new_requests(self):
        previous = timezone.localdate(timezone=WORKSHOP_TIME_ZONE) - timedelta(days=1)
        with self.assertRaisesMessage(ValidationError, 'in the future'):
            self.create(appointment_at=appointment_in_dhaka(previous, time(9)))
        save_weekly_operating_hours(self.workshop, self.schedule(closed=self.day.weekday()))
        with self.assertRaisesMessage(ValidationError, 'opening hours'):
            self.create()
        self.workshop.operating_hours.filter(day_of_week=0).delete()
        with self.assertRaisesMessage(ValidationError, 'has not configured'):
            self.create()

    def test_appointment_boundaries_allow_exact_finish_at_closing(self):
        for hour, minute, error in ((8, 59, 'opening hours'), (18, 0, 'opening hours'), (17, 16, 'after the workshop closes')):
            with self.subTest(hour=hour, minute=minute), self.assertRaisesMessage(ValidationError, error):
                self.create(appointment_at=appointment_in_dhaka(self.day, time(hour, minute)))
        booking = self.create(appointment_at=appointment_in_dhaka(self.day, time(17, 15)))
        self.assertEqual(booking.appointment_end, appointment_in_dhaka(self.day, time(18)))

    def test_overlaps_include_pending_and_accepted_across_workshops_but_not_other_vehicles(self):
        first = self.create()
        with self.assertRaisesMessage(ValidationError, 'overlaps'):
            self.create(workshop_id=self.other_workshop.pk, service_id=self.other_service.pk)
        self.accept(first)
        with self.assertRaisesMessage(ValidationError, 'overlaps'):
            self.create(appointment_at=appointment_in_dhaka(self.day, time(9, 44)))
        adjacent = self.create(appointment_at=appointment_in_dhaka(self.day, time(9, 45)))
        self.assertEqual(adjacent.appointment_at, first.appointment_end)
        different = self.create(vehicle_id=self.make_vehicle(self.customer, 'DEMO-02').pk)
        self.accept(different)
        self.assertEqual(ServiceBooking.objects.filter(status=Status.ACCEPTED, appointment_at=first.appointment_at).count(), 2)

    def test_duplicate_submission_replay_and_database_token_constraint(self):
        data = self.data()
        self.assertEqual(self.client.post(self.request_url, data).status_code, 302)
        self.assertContains(self.client.post(self.request_url, data), 'already submitted')
        booking = ServiceBooking.objects.get()
        booking.pk = None
        booking.reference = 'BK-DIFFERENT'
        with self.assertRaises(IntegrityError), transaction.atomic():
            booking.save(force_insert=True)
        self.assertEqual(ServiceBooking.objects.count(), 1)

    def test_acceptance_revalidates_duration_active_service_workshop_and_hours(self):
        booking = self.create()
        for updates, error in (({'duration_minutes': 90}, 'duration changed'), ({'is_active': False}, 'no longer available')):
            WorkshopService.objects.filter(pk=self.service.pk).update(**updates)
            with self.assertRaisesMessage(ValidationError, error):
                self.accept(booking)
            WorkshopService.objects.filter(pk=self.service.pk).update(duration_minutes=45, is_active=True)
        Workshop.objects.filter(pk=self.workshop.pk).update(is_active=False)
        with self.assertRaisesMessage(ValidationError, 'workshop is inactive'):
            self.accept(booking)
        Workshop.objects.filter(pk=self.workshop.pk).update(is_active=True, is_discoverable=False)
        save_weekly_operating_hours(self.workshop, self.schedule(closed=self.day.weekday()))
        with self.assertRaisesMessage(ValidationError, 'opening hours'):
            self.accept(booking)
        save_weekly_operating_hours(self.workshop, self.schedule())
        WorkshopService.objects.filter(pk=self.service.pk).update(name='Renamed Service', base_price=Decimal('1100'))
        accepted = self.accept(booking)
        self.assertEqual(accepted.service_name, booking.service_name)
        self.assertEqual(accepted.base_price, booking.base_price)
        self.assertIsNotNone(accepted.decided_at)
        self.assertFalse(JobCard.objects.exists())

    def test_owner_rejection_requires_reason_and_terminal_state(self):
        booking = self.create()
        reject = self.owner_url(booking, 'reject')
        self.assertEqual(self.staff.get(reject).status_code, 200)
        self.assertIn('reason', self.staff.post(reject, {'confirmed': 'on'}).context['form'].errors)
        self.assertRedirects(self.staff.post(reject, {'confirmed': 'on', 'reason': 'Closed for training.'}), self.owner_url(booking))
        booking.refresh_from_db()
        self.assertEqual(booking.status, Status.REJECTED)
        self.assertIsNotNone(booking.decided_at)
        self.assertContains(self.client.get(self.customer_url(booking)), 'Closed for training.')
        self.assertEqual(self.staff.post(self.owner_url(booking, 'accept'), {'confirmed': 'on'}).status_code, 409)

    def test_owner_cancelled_booking_cannot_be_accepted_by_a_stale_preview(self):
        booking = self.create()
        self.assertContains(self.staff.get(self.owner_url(booking, 'accept')), 'Confirm this action')
        self.assertRedirects(self.staff.post(self.owner_url(booking, 'cancel'), {'confirmed': 'on'}), self.owner_url(booking))
        self.assertEqual(self.staff.post(self.owner_url(booking, 'accept'), {'confirmed': 'on'}).status_code, 409)
        booking.refresh_from_db()
        self.assertEqual(booking.status, Status.CANCELLED)
        self.assertIsNone(booking.decided_at)

    def test_price_on_inspection_snapshot_preserves_missing_amount(self):
        WorkshopService.objects.filter(pk=self.service.pk).update(pricing_type='inspection', base_price=None)
        response = self.client.post(self.request_url, self.data(contact_email=''))
        booking = ServiceBooking.objects.get()
        self.assertRedirects(response, self.customer_url(booking))
        self.assertIsNone(booking.base_price)
        self.assertEqual(booking.pricing_type, 'inspection')
        self.assertEqual(booking.contact_email, '')
        self.assertContains(self.client.get(response.url), 'Price on inspection')

    def test_customer_cancellation_is_confirmed_future_only_and_releases_slot(self):
        booking = self.accept(self.create())
        url = self.customer_url(booking, 'cancel')
        self.assertContains(self.client.get(url), 'Confirm this action')
        self.assertIn('confirmed', self.client.post(url, {'reason': 'Plans changed.'}).context['form'].errors)
        self.assertRedirects(self.client.post(url, {'confirmed': 'on', 'reason': 'Plans changed.'}), self.customer_url(booking))
        booking.refresh_from_db()
        self.assertEqual(booking.status, Status.CANCELLED)
        self.assertIsNotNone(booking.cancelled_at)
        self.assertIsNotNone(booking.decided_at)
        self.create()
        with patch('bookings.views.timezone.now', return_value=booking.appointment_at + timedelta(minutes=5)):
            current = ServiceBooking.objects.get(status=Status.PENDING)
            self.assertEqual(self.client.post(self.customer_url(current, 'cancel'), {'confirmed': 'on'}).status_code, 409)
        self.assertEqual(self.staff.post(self.owner_url(booking, 'convert'), {'confirmed': 'on'}).status_code, 409)

    def test_roles_foreign_ids_csrf_and_get_requests(self):
        booking = self.create()
        accept = self.owner_url(booking, 'accept')
        self.assertEqual(Client().get(self.customer_url(booking)).status_code, 302)
        self.assertEqual(self.client.post(accept, {'confirmed': 'on'}).status_code, 403)
        self.assertEqual(self.staff.post(self.customer_url(booking, 'cancel'), {'confirmed': 'on'}).status_code, 403)
        guarded = Client(enforce_csrf_checks=True)
        guarded.force_login(self.owner)
        for action in ('accept', 'reject', 'cancel', 'convert'):
            self.assertEqual(guarded.post(self.owner_url(booking, action)).status_code, 403)
        guarded.force_login(self.customer)
        self.assertEqual(guarded.post(self.request_url, self.data()).status_code, 403)
        self.assertEqual(guarded.post(self.customer_url(booking, 'cancel')).status_code, 403)
        self.assertEqual(self.staff.get(accept).status_code, 200)
        booking.refresh_from_db()
        self.assertEqual(booking.status, Status.PENDING)
        self.client.force_login(self.other_customer)
        self.staff.force_login(self.other_owner)
        self.assertEqual(self.client.get(self.customer_url(booking)).status_code, 404)
        self.assertEqual(self.client.post(self.customer_url(booking, 'cancel'), {'confirmed': 'on'}).status_code, 404)
        self.assertEqual(self.staff.get(self.owner_url(booking)).status_code, 404)
        self.assertEqual(self.staff.post(accept, {'confirmed': 'on'}).status_code, 404)
        self.assertNotContains(self.staff.get(reverse('workshops:bookings')), booking.reference)

    def test_booking_directories_filters_dashboard_and_daily_schedule_are_scoped(self):
        accepted = self.accept(self.create())
        pending = self.create(appointment_at=appointment_in_dhaka(self.day + timedelta(days=1), time(9)))
        response = self.staff.get(reverse('workshops:bookings'), {'date': self.day.isoformat(), 'q': accepted.reference, 'status': 'accepted'})
        self.assertEqual(list(response.context['bookings']), [accepted])
        self.assertEqual(list(response.context['daily']), [accepted])
        self.assertContains(self.client.get(reverse('customer_portal:dashboard')), accepted.reference)
        self.assertContains(self.client.get(reverse('customer_portal:dashboard')), pending.reference)
        self.assertContains(self.staff.get(reverse('workshops:dashboard')), '1 pending')
        self.assertContains(self.staff.get(self.owner_url(pending)), 'Other accepted appointments')
        self.assertEqual(list(self.client.get(reverse('customer_portal:bookings'), {'status': 'pending'}).context['bookings']), [pending])

    def test_booking_listing_paginates_and_preserves_filters(self):
        for offset in range(13):
            self.create(appointment_at=appointment_in_dhaka(self.day + timedelta(days=offset), time(9)))
        response = self.client.get(reverse('customer_portal:bookings'), {'status': 'pending', 'period': 'upcoming'})
        self.assertEqual(len(response.context['bookings']), 12)
        self.assertContains(response, 'status=pending&amp;period=upcoming&amp;page=2')
        previous = self.client.get(reverse('customer_portal:bookings'), {'period': 'previous'})
        self.assertContains(previous, 'No bookings match your filters.')

    def test_first_conversion_creates_linked_records_and_one_pending_job(self):
        booking = self.accept(self.create())
        url = self.owner_url(booking, 'convert')
        self.assertContains(self.staff.get(url), 'Conversion preview')
        self.assertFalse(WorkshopCustomer.objects.exists())
        data = {'confirmed': 'on', 'customer': 'new', 'vehicle': 'new'}
        response = self.staff.post(url, data)
        job = JobCard.objects.get()
        link = PersonalVehicleAssociation.objects.get()
        booking.refresh_from_db()
        self.assertRedirects(response, reverse('job_cards:detail', args=[job.pk]))
        self.assertEqual(booking.status, Status.CONVERTED)
        self.assertEqual(booking.job_card, job)
        self.assertEqual(job.status, JobCard.Status.PENDING)
        self.assertEqual(job.complaint, booking.complaint)
        self.assertEqual(job.created_at, booking.converted_at)
        self.assertEqual((link.personal_vehicle, link.workshop_vehicle, job.customer.account), (self.vehicle, job.vehicle, self.customer))
        self.assertEqual(job.customer.full_name, booking.contact_name)
        self.assertEqual(job.customer.phone, booking.contact_phone)
        self.assertContains(self.staff.get(response.url), booking.service_name)
        self.assertRedirects(self.staff.post(url, data), response.url)
        self.assertEqual(JobCard.objects.count(), 1)
        self.assertEqual(WorkshopCustomer.objects.count(), 1)
        self.assertEqual(Vehicle.objects.count(), 1)

    def test_conversion_reuses_verified_vehicle_and_customer_without_clobbering_existing_records(self):
        existing = self.linked()
        vehicle = Vehicle.objects.create(workshop=self.workshop, customer=existing, registration_number='DEMO-01', make='Honda', model='Civic')
        associate_workshop_vehicle(self.customer, self.vehicle, vehicle.pk)
        booking = self.accept(self.create())
        job, created = convert_booking(self.owner, booking.pk, customer_choice=str(existing.pk), vehicle_choice=str(vehicle.pk))
        self.assertTrue(created)
        self.assertEqual((job.customer, job.vehicle), (existing, vehicle))
        self.assertEqual(WorkshopCustomer.objects.get().full_name, 'Taylor Linked')
        self.assertEqual(PersonalVehicleAssociation.objects.count(), 1)

    def test_multiple_linked_records_require_selection_and_vehicle_must_match(self):
        first = self.linked()
        second = self.linked(full_name='Taylor Second')
        vehicle = Vehicle.objects.create(workshop=self.workshop, customer=second, registration_number='WORKSHOP-01', make='Honda', model='Civic')
        booking = self.accept(self.create())
        url = self.owner_url(booking, 'convert')
        self.assertIn('customer', self.staff.post(url, {'confirmed': 'on', 'vehicle': 'new'}).context['form'].errors)
        mismatch = self.staff.post(url, {'confirmed': 'on', 'customer': first.pk, 'vehicle': vehicle.pk})
        self.assertContains(mismatch, 'belonging to the selected customer')
        self.assertFalse(JobCard.objects.exists())
        success = self.staff.post(url, {'confirmed': 'on', 'customer': second.pk, 'vehicle': vehicle.pk})
        self.assertEqual(success.status_code, 302)
        self.assertEqual(JobCard.objects.get().vehicle, vehicle)
        self.assertEqual(WorkshopCustomer.objects.count(), 2)

    def test_possible_unlinked_matches_require_explicit_separate_records(self):
        walk_in = WorkshopCustomer.objects.create(workshop=self.workshop, full_name='Unlinked historical customer', phone='017-0000-0000')
        old_vehicle = Vehicle.objects.create(workshop=self.workshop, customer=walk_in, registration_number='demo-01', make='Honda', model='Civic')
        booking = self.accept(self.create())
        url = self.owner_url(booking, 'convert')
        self.assertContains(self.staff.get(url), 'redeem a linking code first')
        data = {'confirmed': 'on', 'customer': 'new', 'vehicle': 'new'}
        self.assertContains(self.staff.post(url, data), 'confirm creating separate records')
        self.assertFalse(JobCard.objects.exists())
        self.assertEqual(self.staff.post(url, {**data, 'separate_records': 'on'}).status_code, 302)
        job = JobCard.objects.get()
        self.assertNotEqual(job.customer, walk_in)
        self.assertNotEqual(job.vehicle, old_vehicle)
        walk_in.refresh_from_db()
        self.assertIsNone(walk_in.account_id)

    def test_failed_conversion_rolls_back_and_customer_repair_keeps_private_fields_hidden(self):
        booking = self.accept(self.create())
        with patch('bookings.conversion.JobCard.save', side_effect=ValidationError('Check-in could not be saved.')):
            with self.assertRaisesMessage(ValidationError, 'could not be saved'):
                convert_booking(self.owner, booking.pk, customer_choice='new', vehicle_choice='new')
        booking.refresh_from_db()
        self.assertEqual(booking.status, Status.ACCEPTED)
        for model in (WorkshopCustomer, Vehicle, PersonalVehicleAssociation, JobCard):
            self.assertFalse(model.objects.exists())
        job, _ = convert_booking(self.owner, booking.pk, customer_choice='new', vehicle_choice='new')
        JobCard.objects.filter(pk=job.pk).update(diagnosis='PRIVATE-DIAGNOSIS', notes='PRIVATE-NOTES')
        dashboard = reverse('customer_portal:dashboard')
        response = self.client.get(dashboard)
        self.assertContains(response, job.reference)
        self.assertNotContains(response, 'PRIVATE-DIAGNOSIS')
        self.assertNotContains(response, 'PRIVATE-NOTES')
        self.assertEqual(self.client.get(reverse('job_cards:detail', args=[job.pk])).status_code, 403)
        job.status = JobCard.Status.COMPLETED
        job.save(update_fields=['status'])
        response = self.client.get(dashboard)
        self.assertEqual([row['reference'] for row in response.context['history_page']], [job.reference])
        self.assertFalse(list(response.context['active_page']))
