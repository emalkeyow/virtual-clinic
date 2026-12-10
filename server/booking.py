from datetime import datetime

from django.db import transaction
from django.utils import timezone

from server.models import Appointment, ScheduleSlot


class BookingError(Exception):
    """Raised when a slot cannot be booked. The message is safe to show to the user."""


def _slot_datetimes(slot):
    """The aware (start, end) datetimes of a ScheduleSlot, in the current time zone."""
    tz = timezone.get_current_timezone()
    start = timezone.make_aware(datetime.combine(slot.date, slot.start_time), tz)
    end = timezone.make_aware(datetime.combine(slot.date, slot.end_time), tz)
    return start, end


def _reserve_slot(slot):
    """
    Compare-and-set: only one request can flip is_booked from False to True, even if two
    people click the same slot at the same moment (works on SQLite and on other databases).

    :raises BookingError: the slot was already booked
    """
    if not ScheduleSlot.objects.filter(pk=slot.pk, is_booked=False).update(is_booked=True):
        raise BookingError("Sorry, that time slot has just been booked. Please choose another one.")


def book_appointment(form, slot_id, patient_account):
    """
    Books the ScheduleSlot `slot_id` for `patient_account` and creates the Appointment.

    `form` must be a validated AppointmentForm (or subclass). Everything happens in one
    transaction, so either the slot is reserved AND the appointment is saved, or neither.

    :raises BookingError: the slot does not exist, belongs to another doctor, or was already booked
    :return: the saved Appointment
    """
    with transaction.atomic():
        try:
            slot = ScheduleSlot.objects.get(pk=slot_id)
        except ScheduleSlot.DoesNotExist:
            raise BookingError("The selected time slot does not exist. Please choose another one.")

        if slot.doctor_id != form.cleaned_data['doctor'].pk:
            raise BookingError("The selected time slot belongs to a different doctor. "
                               "Please choose a slot of the doctor you selected.")

        _reserve_slot(slot)

        appointment = form.generate(slot, patient_account=patient_account)
        appointment.save()
    return appointment


def release_slot(appointment):
    """
    Frees the slot held by `appointment` so it can be booked again. Does nothing if the
    appointment has no slot (appointments made before slots were linked), or if another
    Active appointment is holding that slot.
    """
    if not appointment.slot_id:
        return
    still_in_use = Appointment.objects.filter(slot_id=appointment.slot_id, status="Active") \
        .exclude(pk=appointment.pk).exists()
    if not still_in_use:
        ScheduleSlot.objects.filter(pk=appointment.slot_id).update(is_booked=False)


def _move_to_slot(appointment, new_slot_id):
    """
    Moves an Active appointment to another slot of the same doctor: reserves the new slot,
    frees the old one and sets the appointment's slot and times (not saved here).

    :raises BookingError: the slot does not exist, belongs to another doctor, or was already booked
    """
    try:
        new_slot = ScheduleSlot.objects.get(pk=new_slot_id)
    except ScheduleSlot.DoesNotExist:
        raise BookingError("The selected time slot does not exist. Please choose another one.")

    if new_slot.doctor_id != appointment.doctor_id:
        raise BookingError("The selected time slot belongs to a different doctor. "
                           "Please choose a slot of this appointment's doctor.")

    if appointment.slot_id == new_slot.pk:
        return  # same slot, nothing to move

    _reserve_slot(new_slot)
    release_slot(appointment)
    appointment.slot = new_slot
    appointment.startTime, appointment.endTime = _slot_datetimes(new_slot)


def update_appointment(appointment, form):
    """
    Saves a validated AppointmentUpdateForm onto `appointment`. If the form carries a new slot,
    the appointment is rescheduled to it (new slot reserved, old slot freed). Everything happens
    in one transaction.

    :raises BookingError: the new slot cannot be booked; nothing is changed in that case
    :return: the saved Appointment
    """
    new_slot_id = form.cleaned_data.get('slot')
    with transaction.atomic():
        if new_slot_id:
            _move_to_slot(appointment, new_slot_id)
        form.assign(appointment)
        appointment.save()
    return appointment