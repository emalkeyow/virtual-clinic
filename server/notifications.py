"""
Appointment notifications.

Appointment events (created / updated / cancelled) are recorded as Notification rows for the
other party and shown on their profile page. There is no inbox or user-to-user messaging.
"""
from server.models import Notification, Action
from django.utils import timezone

from server import logger

datetime_strftime = "%b %d %Y, %I:%M %p"
datet_strftime = "%b %d, %Y"
rime_strftime = "%I:%M %p"

NOTIFICATION_MAX_LENGTH = 200   # Notification.message is a CharField(max_length=200)


def send_message(sender, target, header, body):
    """Records a notification for the `target` account (kept under its name so callers don't change)."""
    text = "{0}: {1}".format(header, body)[:NOTIFICATION_MAX_LENGTH]
    Notification.objects.create(account=target, message=text)
    logger.log(Action.ACTION_APPOINTMENT, 'Notification sent', sender)


def send_appointment_update(request, appointment, target):
    send_message(
        request.user.account,
        target,
        "Appointment updated",
        "{0} updated your appointment for '{1}'. It now starts at {2} and ends at {3}.".format(
            request.user.account.__str__(),
            appointment.description,
            appointment.startTime.strftime(datetime_strftime),
            appointment.endTime.strftime(datetime_strftime)
        )
    )


def send_appointment_cancel(request, appointment, target):
    send_message(
        request.user.account,
        target,
        "Appointment cancelled",
        "{0} cancelled your appointment for '{1}'. It now starts at {2} and ends at {3}.".format(
            request.user.account.__str__(),
            appointment.description,
            appointment.startTime.strftime(datetime_strftime),
            appointment.endTime.strftime(datetime_strftime)
        )
    )


def send_appointment_create(request, appointment, target):
    send_message(
        request.user.account,
        target,
        "Appointment created",
        "{0} created an appointment for '{1}'. It starts at {2} and ends at {3}.".format(
            request.user.account.__str__(),
            appointment.description,
            appointment.startTime.strftime(datetime_strftime),
            appointment.endTime.strftime(datetime_strftime)
        )
    )


def send_appointment_reschedule(actor, appointment, target, old_start=None):
    """Tells `target` (patient or doctor) that the appointment moved to a new time."""
    was = " (was {0})".format(old_start.strftime(datetime_strftime)) if old_start else ""
    send_message(
        actor,
        target,
        "Appointment rescheduled",
        "{0} moved the appointment for '{1}' to {2}{3}. Queue number {4}.".format(
            actor, appointment.description,
            timezone.localtime(appointment.startTime).strftime(datetime_strftime), was,
            appointment.queue_number or "-")
    )


def send_schedule_cancellation(actor, appointment, reason=""):
    """Tells the patient that the doctor's schedule change cancelled their appointment."""
    why = " Reason: {0}.".format(reason) if reason else ""
    send_message(
        actor,
        appointment.patient,
        "Appointment cancelled",
        "{0} is unavailable, so your appointment on {1} was cancelled.{2} Please book another time.".format(
            appointment.doctor, timezone.localtime(appointment.startTime).strftime(datetime_strftime), why)
    )


def send_schedule_blackout_summary(actor, doctor, start_date, end_date, cancelled_count):
    """Tells the doctor that an admin blocked out their dates."""
    days = str(start_date) if start_date == end_date else "{0} to {1}".format(start_date, end_date)
    send_message(
        actor,
        doctor,
        "Schedule blocked",
        "{0} blocked out {1}. {2} appointment(s) were cancelled and their patients notified.".format(
            actor, days, cancelled_count)
    )


QUEUE_MESSAGES = {
    "Checked In": "You are checked in. Your queue number is {token}; please wait to be called.",
    "In Consultation": "Your consultation with {doctor} has started (queue number {token}).",
    "Completed": "Your appointment with {doctor} is complete (queue number {token}). Thank you for visiting.",
}


def send_queue_update(actor, appointment):
    """Tells the patient about a check-in / consultation start / completion."""
    template = QUEUE_MESSAGES.get(appointment.checkin_status)
    if template is None:
        return
    send_message(actor, appointment.patient, "Queue update",
                 template.format(token=appointment.queue_number or "-", doctor=appointment.doctor))

