"""
Bulk schedule tools:

* generate_recurring_slots(): creates many ScheduleSlots at once (date range x weekdays x times),
  skipping anything that overlaps an existing slot, lies in the past or falls on a blackout day.
* apply_blackout(): blocks a doctor's dates, cancels the active appointments on them (freeing and
  closing their slots, notifying every patient) and removes all unused slots on those dates.
"""
from collections import defaultdict
from datetime import datetime, timedelta

from django.db import transaction
from django.utils import timezone

from server import booking, logger, notifications, queueing
from server.models import Action, Appointment, ScheduleBlackout, ScheduleSlot


def blackout_for(doctor, day):
    """The doctor's blackout covering `day`, or None."""
    return ScheduleBlackout.objects.filter(doctor=doctor, start_date__lte=day, end_date__gte=day).first()


def _day_times(day, start_time, end_time, duration_minutes):
    """The (start, end) times of the slots that fit between start_time and end_time on one day."""
    step = timedelta(minutes=duration_minutes)
    current = datetime.combine(day, start_time)
    stop = datetime.combine(day, end_time)
    times = []
    while current + step <= stop:
        times.append((current.time(), (current + step).time()))
        current += step
    return times


def generate_recurring_slots(doctor, start_date, end_date, weekdays, start_time, end_time,
                             duration_minutes, now=None):
    """
    Creates the slots for `doctor` on every date in start_date..end_date whose weekday (Mon=0) is
    in `weekdays`, from start_time to end_time in steps of `duration_minutes`.

    Nothing is ever duplicated or double-booked: a slot is skipped if it overlaps one the doctor
    already has (including ones created earlier in this same run), is already over, or falls on a
    day the doctor has blocked out.

    :return: dict with the counts created, skipped_overlap, skipped_past, skipped_blackout
    """
    tz = timezone.get_current_timezone()
    now = now or timezone.now()
    result = {'created': 0, 'skipped_overlap': 0, 'skipped_past': 0, 'skipped_blackout': 0}
    weekdays = set(int(d) for d in weekdays)

    with transaction.atomic():
        existing = defaultdict(list)
        for slot in ScheduleSlot.objects.filter(doctor=doctor, date__range=(start_date, end_date)):
            existing[slot.date].append((slot.start_time, slot.end_time))
        blackouts = list(ScheduleBlackout.objects.filter(doctor=doctor, start_date__lte=end_date,
                                                         end_date__gte=start_date))
        new_slots = []
        day = start_date
        while day <= end_date:
            if day.weekday() in weekdays:
                blocked = any(b.covers(day) for b in blackouts)
                for slot_start, slot_end in _day_times(day, start_time, end_time, duration_minutes):
                    if blocked:
                        result['skipped_blackout'] += 1
                    elif timezone.make_aware(datetime.combine(day, slot_end), tz) <= now:
                        result['skipped_past'] += 1
                    elif any(slot_start < e and slot_end > s for s, e in existing[day]):
                        result['skipped_overlap'] += 1
                    else:
                        new_slots.append(ScheduleSlot(doctor=doctor, date=day, start_time=slot_start,
                                                      end_time=slot_end))
                        existing[day].append((slot_start, slot_end))
                        result['created'] += 1
            day += timedelta(days=1)
        ScheduleSlot.objects.bulk_create(new_slots)
    return result


def describe_generation(result):
    """One-sentence summary of generate_recurring_slots() for the user."""
    text = "{0} time slot(s) created.".format(result['created'])
    skipped = []
    if result['skipped_overlap']:
        skipped.append("{0} overlapped existing slots".format(result['skipped_overlap']))
    if result['skipped_past']:
        skipped.append("{0} were already in the past".format(result['skipped_past']))
    if result['skipped_blackout']:
        skipped.append("{0} fell on blocked-out days".format(result['skipped_blackout']))
    if skipped:
        text += " Skipped: " + ", ".join(skipped) + "."
    return text


def apply_blackout(doctor, start_date, end_date, reason, actor):
    """
    Blocks `doctor` out from start_date to end_date (inclusive), in one transaction:

    1. records the blackout (so no new slots can be added on those days),
    2. cancels every Active appointment of the doctor starting on those days, which frees its slot,
    3. deletes every slot of the doctor on those days that nobody holds any more,
    4. notifies each affected patient (and the doctor, when an admin did it).

    Completed appointments are left alone.

    :return: dict with blackout, cancelled (number of appointments) and slots_removed
    """
    lo, _ = queueing.day_bounds(start_date)
    _, hi = queueing.day_bounds(end_date)
    with transaction.atomic():
        blackout = ScheduleBlackout.objects.create(doctor=doctor, start_date=start_date, end_date=end_date,
                                                   reason=reason, created_by=actor)
        affected = list(Appointment.objects.select_for_update().select_related('patient__profile', 'doctor__profile')
                        .filter(doctor=doctor, status="Active", startTime__gte=lo, startTime__lt=hi))
        for appointment in affected:
            booking.cancel_appointment(appointment)

        held = Appointment.objects.filter(status="Active", slot__isnull=False).values('slot')
        unused = ScheduleSlot.objects.filter(doctor=doctor, date__range=(start_date, end_date)).exclude(pk__in=held)
        slots_removed = unused.count()
        unused.delete()

        for appointment in affected:
            notifications.send_schedule_cancellation(actor, appointment, reason)
        if actor != doctor:
            notifications.send_schedule_blackout_summary(actor, doctor, start_date, end_date, len(affected))
        logger.log(Action.ACTION_APPOINTMENT,
                   'Day off {0}: {1} appointment(s) cancelled'.format(doctor, len(affected))[:100], actor)
    return {'blackout': blackout, 'cancelled': len(affected), 'slots_removed': slots_removed}
