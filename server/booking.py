from datetime import datetime, timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from server.models import Account, Appointment, ScheduleSlot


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


def _reopen(appointment, new_slot_id):
    """
    Makes a Cancelled appointment Active again: its old time slot is reserved again, or a new
    slot of the same doctor is chosen. Sets the slot and times (not saved here).

    :raises BookingError: no slot to hold, the slot does not exist / belongs to another doctor,
                          or the slot has been booked by someone else in the meantime
    """
    if new_slot_id:
        try:
            target = ScheduleSlot.objects.get(pk=new_slot_id)
        except ScheduleSlot.DoesNotExist:
            raise BookingError("The selected time slot does not exist. Please choose another one.")
        if target.doctor_id != appointment.doctor_id:
            raise BookingError("The selected time slot belongs to a different doctor. "
                               "Please choose a slot of this appointment's doctor.")
    elif appointment.slot_id:
        target = appointment.slot
    else:
        raise BookingError("This appointment has no time slot any more. "
                           "Choose a new time below to make it active again.")

    _reserve_slot(target)   # raises BookingError if someone else took it in the meantime
    appointment.slot = target
    appointment.startTime, appointment.endTime = _slot_datetimes(target)


def _remove_completed_slot(appointment):
    """
    A completed session is done, so its schedule slot is removed from the schedule. The
    appointment itself is kept (with its date and time) but no longer points at the slot.
    """
    slot_id = appointment.slot_id
    if not slot_id:
        return
    appointment.slot = None
    appointment.save()
    # Never remove a slot another active appointment is still holding
    if not Appointment.objects.filter(slot_id=slot_id, status="Active").exists():
        ScheduleSlot.objects.filter(pk=slot_id).delete()


def update_appointment(appointment, form):
    """
    Saves a validated AppointmentUpdateForm onto `appointment`.

    * If the form carries a new slot, the appointment is rescheduled to it (new slot reserved,
      old slot freed).
    * If the form carries a status (doctors and admins only):
        Active -> Completed  the session is done; its slot is removed from the schedule
        Active -> Cancelled  the slot is freed so it can be booked again
        Cancelled -> Active  the appointment is reopened; its slot is reserved again
                             (or a new slot is chosen)
      A Completed appointment is final and cannot be changed any more.
    Everything happens in one transaction.

    :raises BookingError: the change is not allowed, or the slot cannot be booked; nothing is
                          changed in that case
    :return: the saved Appointment
    """
    new_slot_id = form.cleaned_data.get('slot')
    old_status = appointment.status
    # Patients' forms have no status field: the status then stays as it is
    new_status = form.cleaned_data.get('status') or old_status
    if old_status == "Completed":
        raise BookingError("A completed appointment can no longer be changed.")
    if old_status == "Cancelled" and new_status == "Completed":
        raise BookingError("A cancelled appointment can only be reopened (status Active).")
    if new_slot_id and new_status != "Active":
        raise BookingError("Set the status to Active to move the appointment to another time.")

    with transaction.atomic():
        if new_status == "Active" and old_status != "Active":
            _reopen(appointment, new_slot_id)
        elif new_slot_id:
            _move_to_slot(appointment, new_slot_id)
        elif new_status == "Cancelled" and old_status != "Cancelled":
            release_slot(appointment)
        form.assign(appointment)
        appointment.status = new_status
        _sync_checkin_status(appointment, old_status)
        appointment.save()
        if new_status == "Completed":
            _remove_completed_slot(appointment)
    return appointment


# ---------------------------------------------------------------------------------------------
# Check-in status, cancelling, completing
# ---------------------------------------------------------------------------------------------

def _sync_checkin_status(appointment, old_status):
    """Keeps appointment.checkin_status in line with the booking status after a status change."""
    if appointment.status == "Completed":
        appointment.checkin_status = Appointment.CHECKIN_COMPLETED
    elif appointment.status == "Cancelled":
        appointment.checkin_status = Appointment.CHECKIN_CANCELLED
    elif old_status != "Active":
        appointment.checkin_status = Appointment.CHECKIN_SCHEDULED   # reopened


def cancel_appointment(appointment):
    """
    Cancels an Active appointment and frees its slot, in one transaction. The caller checks
    who may cancel. Returns True if it was cancelled, False if it was not Active.
    """
    with transaction.atomic():
        if appointment.status != "Active":
            return False
        appointment.status = "Cancelled"
        appointment.checkin_status = Appointment.CHECKIN_CANCELLED
        appointment.save()
        release_slot(appointment)      # the slot can be booked again
    return True


def complete_appointment(appointment):
    """
    Marks an Active appointment Completed (final). Like the status change on the update page, its
    slot is removed from the schedule.
    """
    with transaction.atomic():
        appointment.status = "Completed"
        appointment.checkin_status = Appointment.CHECKIN_COMPLETED
        appointment.save()
        _remove_completed_slot(appointment)
    return appointment


# ---------------------------------------------------------------------------------------------
# Cancellation / reschedule cutoff for patients
# ---------------------------------------------------------------------------------------------

def cutoff_hours():
    return getattr(settings, 'APPOINTMENT_CUTOFF_HOURS', 2)


def cutoff_message():
    hours = cutoff_hours()
    return ("Appointments cannot be cancelled or rescheduled by patients within {0} hour{1} of the start time. "
            "Please contact the clinic.".format(hours, "" if hours == 1 else "s"))


def within_cutoff(appointment, now=None):
    """True if the appointment starts in less than APPOINTMENT_CUTOFF_HOURS (or has already started)."""
    now = now or timezone.now()
    return appointment.startTime - now < timedelta(hours=cutoff_hours())


def patient_is_locked_out(account, appointment, now=None):
    """Patients are blocked inside the cutoff window; doctors and admins never are."""
    return account.role == Account.ACCOUNT_PATIENT and within_cutoff(appointment, now)


# ---------------------------------------------------------------------------------------------
# One-click reschedule
# ---------------------------------------------------------------------------------------------

def reschedule_appointment(appointment, new_slot_id, account):
    """
    Moves an Active appointment to another free slot of the same doctor, in ONE transaction:
    the new slot is reserved, the old slot is freed, the appointment gets the new slot and times
    (and a new queue token if the day changed) and goes back to 'Scheduled'.

    Patients are blocked inside the cutoff window; doctors and admins are not.

    :raises BookingError: not allowed, slot missing / taken / in the past / another doctor's, or the
                          patient has another appointment at that time. Nothing changes then.
    :return: (appointment, old_start_time)
    """
    with transaction.atomic():
        appointment = Appointment.objects.select_for_update().get(pk=appointment.pk)
        if appointment.status != "Active":
            raise BookingError("Only active appointments can be rescheduled.")
        if patient_is_locked_out(account, appointment):
            raise BookingError(cutoff_message())
        if appointment.checkin_status != Appointment.CHECKIN_SCHEDULED:
            raise BookingError("This appointment is already checked in and can no longer be rescheduled.")

        try:
            new_slot = ScheduleSlot.objects.get(pk=new_slot_id)
        except (ScheduleSlot.DoesNotExist, ValueError, TypeError):
            raise BookingError("The selected time slot does not exist. Please choose another one.")
        if new_slot.pk == appointment.slot_id:
            raise BookingError("That is already the time of this appointment.")
        start, end = _slot_datetimes(new_slot)
        if start <= timezone.now():
            raise BookingError("You cannot move an appointment to a time that has already passed.")
        clash = Appointment.objects.filter(patient=appointment.patient, status="Active",
                                           startTime__lt=end, endTime__gt=start).exclude(pk=appointment.pk)
        if clash.exists():
            raise BookingError("The patient already has another appointment at that time.")

        old_start = appointment.startTime
        _move_to_slot(appointment, new_slot.pk)       # validates the doctor, reserves new, frees old
        appointment.checkin_status = Appointment.CHECKIN_SCHEDULED
        appointment.save()                            # a new day also means a new queue token
    return appointment, old_start


def free_future_slots(doctor_account):
    """The free slots of a doctor that have not started yet, soonest first."""
    now = timezone.now()
    slots = ScheduleSlot.objects.filter(doctor=doctor_account, is_booked=False,
                                        date__gte=timezone.localdate()).order_by('date', 'start_time')
    return [slot for slot in slots if _slot_datetimes(slot)[0] > now]

