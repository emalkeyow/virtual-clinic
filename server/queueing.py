"""
Daily queue tokens, the check-in flow and the "Now Serving / Up Next" summary.

* Every appointment gets a token such as "Q-003": numbered per doctor per day, never reused
  (a cancelled appointment keeps its number). Appointment.save() calls ensure_queue_number().
* On the day, a doctor or admin moves the patient through
      Scheduled -> Checked In / Waiting -> In Consultation -> Completed
  with advance_checkin(). Completing also completes the booking (status "Completed").
"""
from datetime import datetime, timedelta

from django.db import transaction
from django.utils import timezone

from server import notifications
from server.models import Appointment

ACTIONS = {
    # action: (checkin status it is allowed from, checkin status it leads to)
    'check_in': (Appointment.CHECKIN_SCHEDULED, Appointment.CHECKIN_WAITING),
    'start': (Appointment.CHECKIN_WAITING, Appointment.CHECKIN_IN_CONSULTATION),
    'complete': (Appointment.CHECKIN_IN_CONSULTATION, Appointment.CHECKIN_COMPLETED),
}
ACTION_LABELS = {'check_in': "Check In", 'start': "Start Consultation", 'complete': "Complete"}


class QueueError(Exception):
    """A queue change that is not allowed. The message is safe to show to the user."""


def _aware(value):
    if timezone.is_naive(value):
        return timezone.make_aware(value, timezone.get_current_timezone())
    return value


def local_date(moment):
    return timezone.localtime(_aware(moment)).date()


def day_bounds(day):
    """The aware [start, end) datetimes of a local calendar day."""
    tz = timezone.get_current_timezone()
    start = timezone.make_aware(datetime.combine(day, datetime.min.time()), tz)
    return start, start + timedelta(days=1)


def format_token(number):
    return "Q-{0:03d}".format(number)


def next_queue_number(doctor_id, day, exclude_pk=None):
    used = Appointment.objects.filter(doctor_id=doctor_id, queue_date=day).exclude(pk=exclude_pk) \
        .values_list('queue_number', flat=True)
    highest = 0
    for token in used:
        try:
            highest = max(highest, int(token.split('-')[1]))
        except (AttributeError, IndexError, ValueError):
            continue
    return format_token(highest + 1)


def ensure_queue_number(appointment):
    """
    Makes sure `appointment` has the token of its day (a new day, e.g. after a reschedule, means a
    new token). Does not save. Returns True if a new number was assigned.
    """
    if not appointment.startTime or not appointment.doctor_id:
        return False
    day = local_date(appointment.startTime)
    if appointment.queue_number and appointment.queue_date == day:
        return False
    appointment.queue_date = day
    appointment.queue_number = next_queue_number(appointment.doctor_id, day, appointment.pk)
    return True


def advance_checkin(appointment, action, actor):
    """
    Moves an Active appointment one step along the queue and notifies the patient.

    :param action: 'check_in', 'start' or 'complete'
    :raises QueueError: unknown action, appointment not Active, or not at the right step
    """
    if action not in ACTIONS:
        raise QueueError("Unknown queue action.")
    allowed_from, goes_to = ACTIONS[action]
    with transaction.atomic():
        appointment = Appointment.objects.select_for_update().get(pk=appointment.pk)
        if appointment.status != "Active":
            raise QueueError("Only active appointments can be moved along the queue.")
        if appointment.checkin_status != allowed_from:
            raise QueueError("This patient is '{0}'; '{1}' is not possible now.".format(
                appointment.get_checkin_status_display(), ACTION_LABELS[action]))
        if goes_to == Appointment.CHECKIN_COMPLETED:
            from server.booking import complete_appointment
            complete_appointment(appointment)       # status Completed + slot removed + checkin Completed
        else:
            appointment.checkin_status = goes_to
            appointment.save()
    notifications.send_queue_update(actor, appointment)
    return appointment


def doctor_queue(doctor_account, day=None):
    """Today's queue of one doctor: who is being served, who is next, how many are waiting."""
    day = day or timezone.localdate()
    lo, hi = day_bounds(day)
    appointments = list(Appointment.objects.filter(
        doctor=doctor_account, status="Active", startTime__gte=lo, startTime__lt=hi)
        .select_related('patient__profile').order_by('startTime', 'pk'))
    now_serving = next((a for a in appointments if a.checkin_status == Appointment.CHECKIN_IN_CONSULTATION), None)
    waiting = [a for a in appointments if a.checkin_status == Appointment.CHECKIN_WAITING]
    scheduled = [a for a in appointments if a.checkin_status == Appointment.CHECKIN_SCHEDULED]
    up_next = (waiting or scheduled or [None])[0]
    return {
        'doctor': doctor_account,
        'appointments': appointments,
        'now_serving': now_serving,
        'up_next': up_next,
        'waiting_count': len(waiting),
        'remaining_count': len(waiting) + len(scheduled),
        'total_today': len(appointments),
    }


def patient_queue(patient_account, day=None):
    """For each of the patient's appointments today: their token, who is served now, how many are ahead."""
    day = day or timezone.localdate()
    lo, hi = day_bounds(day)
    mine = Appointment.objects.filter(patient=patient_account, status="Active", startTime__gte=lo, startTime__lt=hi) \
        .select_related('doctor__profile').order_by('startTime')
    rows = []
    for appointment in mine:
        queue = doctor_queue(appointment.doctor, day)
        ahead = [a for a in queue['appointments']
                 if a.pk != appointment.pk and (a.startTime, a.pk) < (appointment.startTime, appointment.pk)]
        rows.append({
            'appointment': appointment,
            'now_serving': queue['now_serving'],
            'ahead': len(ahead),
        })
    return rows


def queue_context(account):
    """Template data for the Now Serving / Up Next card (doctors and patients only; else None)."""
    from server.models import Account
    if account.role == Account.ACCOUNT_DOCTOR:
        return {'role': 'doctor', 'queue': doctor_queue(account), 'today': timezone.localdate()}
    if account.role == Account.ACCOUNT_PATIENT:
        return {'role': 'patient', 'rows': patient_queue(account), 'today': timezone.localdate()}
    return None
