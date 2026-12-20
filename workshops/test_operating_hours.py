from datetime import datetime, time, timezone as utc_timezone
from unittest.mock import patch

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User

from .models import Workshop, WorkshopOperatingHours
from .operating_hours import WEEKDAYS, is_workshop_open, save_weekly_operating_hours, weekly_operating_hours


class WorkshopOperatingHoursTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username='hours-owner', role=User.Role.WORKSHOP_ADMIN)
        other_owner = User.objects.create_user(username='other-hours-owner', role=User.Role.WORKSHOP_ADMIN)
        cls.workshop = Workshop.objects.create(owner=cls.owner, name='Fictional Dhaka Garage')
        cls.other_workshop = Workshop.objects.create(owner=other_owner, name='Never Shown Workshop')

    def setUp(self):
        self.client.force_login(self.owner)
        self.hours = reverse('workshops:hours')
        self.profile = reverse('workshops:profile')

    def weekly_form(self):
        return {
            key: value
            for day in WEEKDAYS
            for key, value in (
                ((f'is_closed_{day}', 'on'), (f'opens_at_{day}', ''), (f'closes_at_{day}', '')) if day == 4 else
                ((f'opens_at_{day}', '09:00'), (f'closes_at_{day}', '18:00'))
            )
        }

    def snapshot(self, workshop):
        return list(workshop.operating_hours.values())

    def test_get_renders_seven_day_editor_and_missing_schedule_without_mutation(self):
        response = self.client.get(self.hours, {'workshop': self.other_workshop.pk})
        for label in WorkshopOperatingHours.Weekday.labels:
            self.assertContains(response, f'<legend>{label}</legend>', html=True)
        for field in ('is_closed', 'opens_at', 'closes_at'):
            for day in WEEKDAYS:
                self.assertContains(response, f'name="{field}_{day}"')
        self.assertContains(response, 'Asia/Dhaka')
        response = self.client.get(self.profile)
        self.assertContains(response, 'Operating hours not configured')
        self.assertNotContains(response, 'Open now')
        self.assertNotContains(response, 'Closed now')
        self.assertFalse(WorkshopOperatingHours.objects.exists())
        self.assertEqual(settings.TIME_ZONE, 'UTC')

    def test_full_week_saves_and_updates_existing_rows_only_in_owned_workshop(self):
        other = WorkshopOperatingHours.objects.create(workshop=self.other_workshop, day_of_week=0, is_closed=True)
        self.assertRedirects(self.client.post(self.hours, self.weekly_form()), self.profile)
        saved = weekly_operating_hours(self.workshop)
        self.assertEqual(set(saved), set(WEEKDAYS))
        self.assertEqual((saved[0].opens_at, saved[0].closes_at, saved[0].is_closed), (time(9), time(18), False))
        self.assertEqual((saved[4].opens_at, saved[4].closes_at, saved[4].is_closed), (None, None, True))
        editor = self.client.get(self.hours)
        self.assertContains(editor, 'value="09:00"', count=6)
        self.assertContains(editor, 'value="18:00"', count=6)
        updated = {**self.weekly_form(), 'opens_at_0': '08:00'}
        for _ in range(2):
            self.assertRedirects(self.client.post(self.hours, updated), self.profile)
        resaved = weekly_operating_hours(self.workshop)
        self.assertEqual(resaved[0].opens_at, time(8))
        self.assertEqual({row.pk for row in saved.values()}, {row.pk for row in resaved.values()})
        self.assertEqual(list(self.other_workshop.operating_hours.all()), [other])
        self.assertEqual(WorkshopOperatingHours.objects.count(), 8)

    def test_invalid_week_keeps_all_previous_rows(self):
        self.client.post(self.hours, self.weekly_form())
        prior = self.snapshot(self.workshop)
        invalid = (
            ({'closes_at_1': ''}, 'closes_at_1'), ({'opens_at_2': ''}, 'opens_at_2'),
            ({'closes_at_3': '08:00'}, 'closes_at_3'), ({'closes_at_3': '09:00'}, 'closes_at_3'),
            ({'opens_at_4': '09:00'}, 'opens_at_4'), ({'closes_at_4': '18:00'}, 'closes_at_4'),
            ({'opens_at_5': '25:00'}, 'opens_at_5'),
        )
        for changes, field in invalid:
            with self.subTest(changes=changes):
                response = self.client.post(self.hours, {**self.weekly_form(), 'opens_at_0': '08:00', **changes})
                self.assertEqual(response.status_code, 200)
                self.assertIn(field, response.context['form'].errors)
                self.assertEqual(self.snapshot(self.workshop), prior)

    def test_all_closed_week_is_valid_and_displays_closed(self):
        response = self.client.post(self.hours, {f'is_closed_{day}': 'on' for day in WEEKDAYS})
        self.assertRedirects(response, self.profile)
        rows = self.workshop.operating_hours.all()
        self.assertEqual(rows.filter(is_closed=True, opens_at__isnull=True, closes_at__isnull=True).count(), 7)
        self.assertContains(self.client.get(self.profile), 'Closed now')

    def test_incomplete_schedule_and_forged_fields_are_rejected(self):
        for form_data in ({'opens_at_0': '09:00', 'closes_at_0': '18:00'},
                          {**self.weekly_form(), 'workshop_id': self.other_workshop.pk},
                          {**self.weekly_form(), 'day_of_week_0': 7}):
            response = self.client.post(self.hours, form_data)
            self.assertTrue(response.context['form'].errors)
            self.assertFalse(WorkshopOperatingHours.objects.exists())
        with self.assertRaises(ValidationError):
            save_weekly_operating_hours(self.workshop, {0: {'is_closed': True, 'opens_at': None, 'closes_at': None}})

    def test_partial_legacy_schedule_does_not_show_open_or_closed_status(self):
        WorkshopOperatingHours.objects.create(workshop=self.workshop, day_of_week=0, opens_at=time(9), closes_at=time(18))
        self.assertIsNone(is_workshop_open(weekly_operating_hours(self.workshop)))
        response = self.client.get(self.profile)
        self.assertContains(response, 'Operating hours not configured')
        self.assertNotContains(response, 'Open now')
        self.assertNotContains(response, 'Closed now')
        self.assertEqual(WorkshopOperatingHours.objects.count(), 1)

    def test_dhaka_boundaries_are_opening_inclusive_closing_exclusive(self):
        self.client.post(self.hours, self.weekly_form())
        schedule = weekly_operating_hours(self.workshop)
        cases = (
            (datetime(2026, 12, 14, 2, 59, 59), False),
            (datetime(2026, 12, 14, 3), True),
            (datetime(2026, 12, 14, 11, 59, 59), True),
            (datetime(2026, 12, 14, 12), False),
            (datetime(2026, 12, 18, 5), False),  # Friday is closed.
        )
        with timezone.override('America/Los_Angeles'):
            for instant, expected in cases:
                with self.subTest(instant=instant):
                    self.assertEqual(is_workshop_open(schedule, at=instant.replace(tzinfo=utc_timezone.utc)), expected)
        self.client.post(self.hours, {**self.weekly_form(), 'opens_at_0': '00:00'})
        schedule = weekly_operating_hours(self.workshop)
        self.assertTrue(is_workshop_open(schedule, at=datetime(2026, 12, 13, 18, tzinfo=utc_timezone.utc)))
        self.assertFalse(is_workshop_open(schedule, at=datetime(2026, 12, 13, 17, 59, tzinfo=utc_timezone.utc)))

    def test_profile_uses_stored_schedule_and_open_status(self):
        self.client.post(self.hours, self.weekly_form())
        with patch('workshops.operating_hours.timezone.now', return_value=datetime(2026, 12, 14, 3, tzinfo=utc_timezone.utc)):
            response = self.client.get(self.profile)
        self.assertContains(response, 'Open now')
        for day in WorkshopOperatingHours.Weekday.labels:
            self.assertContains(response, day)
        self.assertContains(response, '<time datetime="09:00">09:00</time>', count=6, html=True)
        self.assertContains(response, '<li><strong>Friday</strong><span>Closed</span></li>', html=True)

    def test_database_and_model_reject_duplicate_weekdays_and_invalid_time_pairs(self):
        WorkshopOperatingHours.objects.create(workshop=self.workshop, day_of_week=0, is_closed=True)
        for fields in (
            {'day_of_week': 0, 'is_closed': True}, {'day_of_week': 7, 'is_closed': True},
            {'day_of_week': 1, 'is_closed': True, 'opens_at': time(9)}, {'day_of_week': 1, 'opens_at': time(9)},
            {'day_of_week': 1, 'opens_at': time(9), 'closes_at': time(9)},
            {'day_of_week': 1, 'opens_at': time(23), 'closes_at': time(2)},
        ):
            with self.subTest(fields=fields):
                with self.assertRaises(ValidationError):
                    WorkshopOperatingHours(workshop=self.workshop, **fields).full_clean()
                with self.assertRaises(IntegrityError), transaction.atomic():
                    WorkshopOperatingHours.objects.create(workshop=self.workshop, **fields)
        self.assertEqual(self.workshop.operating_hours.count(), 1)
