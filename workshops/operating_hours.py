from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.utils import timezone

from .models import WorkshopOperatingHours


WORKSHOP_TIME_ZONE = ZoneInfo('Asia/Dhaka')
WEEKDAYS = tuple(WorkshopOperatingHours.Weekday.values)


def weekly_operating_hours(workshop):
    return {day.day_of_week: day for day in workshop.operating_hours.all()}


def is_workshop_open(schedule, *, at=None):
    """Return None if unconfigured, otherwise whether the workshop is open at an aware instant."""
    if schedule.keys() != set(WEEKDAYS):
        return None
    local = timezone.localtime(timezone.now() if at is None else at, WORKSHOP_TIME_ZONE)
    day = schedule[local.weekday()]
    return not day.is_closed and day.opens_at <= local.time() < day.closes_at


def save_weekly_operating_hours(workshop, days):
    if days.keys() != set(WEEKDAYS):
        raise ValidationError('Provide operating hours for all seven weekdays.')
    records = [WorkshopOperatingHours(workshop=workshop, day_of_week=day, **days[day]) for day in WEEKDAYS]
    for record in records:
        record.clean_fields(exclude={'workshop'})
        record.clean()
    # One ordered upsert makes the complete week visible together and preserves existing row IDs.
    return WorkshopOperatingHours.objects.bulk_create(
        records, update_conflicts=True, unique_fields=['workshop', 'day_of_week'],
        update_fields=['is_closed', 'opens_at', 'closes_at'],
    )
