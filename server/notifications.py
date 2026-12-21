"""
Appointment notifications.

Appointment events (created / updated / cancelled) are recorded as Notification rows for the
other party and shown on their profile page. There is no inbox or user-to-user messaging.
"""
from server.models import Notification, Action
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