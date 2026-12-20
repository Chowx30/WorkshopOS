from concurrent.futures import ThreadPoolExecutor
from datetime import time, timedelta
from threading import Barrier, Event
from unittest.mock import patch
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.db import connection, connections
from django.test import TransactionTestCase, skipUnlessDBFeature
from django.utils import timezone

from accounts.models import User
from job_cards.models import JobCard
from notifications.models import Notification
from workshops.discovery import discoverable_workshops
from workshops.operating_hours import WORKSHOP_TIME_ZONE

from . import tests as booking_fixtures
from .conversion import conversion_options, convert_booking
from .models import ServiceBooking
from .services import Status, appointment_in_dhaka, create_booking, decide_booking


@skipUnlessDBFeature('has_select_for_no_key_update')
class PostgreSQLBookingConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.customer = User.objects.create_user(username='race-booking-customer')
        self.owner = User.objects.create_user(username='race-booking-owner', role=User.Role.WORKSHOP_ADMIN)
        self.outsider = User.objects.create_user(username='race-booking-owner-other', role=User.Role.WORKSHOP_ADMIN)
        fixture = booking_fixtures.BookingTests
        self.workshop = fixture.make_workshop(self.owner, 'Fictional concurrency garage')
        self.other_workshop = fixture.make_workshop(self.outsider, 'Second fictional garage')
        self.service = fixture.make_service(self.workshop)
        self.other_service = fixture.make_service(self.other_workshop)
        self.vehicle = fixture.make_vehicle(self.customer, 'RACE-01')
        self.second_vehicle = fixture.make_vehicle(self.customer, 'RACE-02')
        self.appointment = appointment_in_dhaka(timezone.localdate(timezone=WORKSHOP_TIME_ZONE) + timedelta(days=2), time(9))

    def create(self, service, vehicle):
        return create_booking(
            self.customer, workshop_id=service.workshop_id, service_id=service.pk, vehicle_id=vehicle.pk,
            appointment_at=self.appointment, submission_token=uuid4(), contact_name='Fictional customer',
            contact_phone='0000000123', contact_email='', complaint='Fictional concurrency check',
        )

    def race(self, first, second):
        start = Barrier(2)

        def run(action):
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET lock_timeout = '5s'")
                start.wait(timeout=8)
                return action()
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            return list(executor.map(run, (first, second), timeout=20))

    def test_overlapping_requests_for_the_same_vehicle_across_workshops_allow_one(self):
        def attempt(service):
            try:
                return self.create(service, self.vehicle)
            except ValidationError as error:
                self.assertIn('overlaps this appointment', str(error))
                return None
        outcomes = self.race(lambda: attempt(self.service), lambda: attempt(self.other_service))
        self.assertEqual(sum(outcome is not None for outcome in outcomes), 1)
        self.assertEqual(ServiceBooking.objects.count(), 1)
        self.assertEqual(Notification.objects.count(), 1)

    def test_concurrent_conversion_submissions_create_one_job_and_event(self):
        booking = self.create(self.service, self.vehicle)
        decide_booking(self.owner, booking.pk, Status.ACCEPTED)

        def convert():
            return convert_booking(self.owner, booking.pk, customer_choice='new', vehicle_choice='new')[1]

        self.assertCountEqual(self.race(convert, convert), [True, False])
        self.assertEqual(JobCard.objects.count(), 1)
        self.assertEqual(Notification.objects.filter(event_key=f'booking:{booking.pk}:converted').count(), 1)

    def test_conversion_and_new_booking_for_another_vehicle_avoid_account_lock_inversion(self):
        booking = self.create(self.service, self.vehicle)
        decide_booking(self.owner, booking.pk, Status.ACCEPTED)
        conversion_has_workshop = Event()
        request_has_vehicle = Event()

        def select_conversion_options(*args):
            conversion_has_workshop.set()
            self.assertTrue(request_has_vehicle.wait(timeout=8))
            return conversion_options(*args)

        def select_discoverable_workshops():
            request_has_vehicle.set()
            return discoverable_workshops()

        def convert():
            return convert_booking(self.owner, booking.pk, customer_choice='new', vehicle_choice='new')[1]

        def submit():
            self.assertTrue(conversion_has_workshop.wait(timeout=8))
            return self.create(self.service, self.second_vehicle)

        with patch('bookings.conversion.conversion_options', side_effect=select_conversion_options), \
                patch('bookings.services.discoverable_workshops', side_effect=select_discoverable_workshops):
            converted, request = self.race(convert, submit)
        self.assertTrue(converted)
        self.assertEqual(request.personal_vehicle_id, self.second_vehicle.pk)
        self.assertEqual(ServiceBooking.objects.count(), 2)
