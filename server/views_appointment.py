from django.shortcuts import render
from django.http import HttpResponseRedirect
from django.db.models import Q
from django.utils.http import url_has_allowed_host_and_scheme

from server.forms import AppointmentForm, AppointmentUpdateForm
from server.models import Account, Appointment, Action
from server import views
from server import appointment
from server import booking
from server import logger
from server import notifications
from server import queueing

from django.shortcuts import render, get_object_or_404
from django.http import HttpResponseRedirect
from django.contrib.auth.decorators import login_required

from server.models import Account, Appointment, ScheduleSlot
from server.forms import WalkInAppointmentForm
from server.booking import book_appointment, update_appointment, BookingError
from server import views


def list_view(request):
    # 1. Add Account.ACCOUNT_ADMIN to allowed roles
    authentication_result = views.authentication_check(
        request,
        [Account.ACCOUNT_PATIENT, Account.ACCOUNT_DOCTOR, Account.ACCOUNT_ADMIN]
    )
    if authentication_result is not None:
        return authentication_result

    # Get template data from session
    template_data = views.parse_session(request)

    # Proceed with rest of the view
    appointment.parse_appointment_cancel(request, template_data)     # parse appointment cancelling

    # 2. Filter query based on role
    if request.user.account.role == Account.ACCOUNT_DOCTOR:
        template_data['query'] = Appointment.objects.filter(doctor=request.user.account)
    elif request.user.account.role == Account.ACCOUNT_PATIENT:
        template_data['query'] = Appointment.objects.filter(patient=request.user.account)
    else:
        # Admins (role 30) reach this branch and view all system appointments
        template_data['query'] = Appointment.objects.all()

    # Patients cannot cancel / reschedule inside the cutoff window: flag those rows so the page can say so
    template_data['query'] = list(template_data['query'].select_related('doctor__profile', 'patient__profile', 'hospital'))
    for item in template_data['query']:
        item.cutoff_locked = item.status == "Active" and booking.patient_is_locked_out(request.user.account, item)
    template_data['cutoff_hours'] = booking.cutoff_hours()
    return render(request, 'virtualclinic/appointment/list.html', template_data)

def calendar_view(request):
    # Authentication check (admins can see the clinic-wide calendar, like the list view)
    authentication_result = views.authentication_check(
        request,
        [Account.ACCOUNT_PATIENT, Account.ACCOUNT_DOCTOR, Account.ACCOUNT_ADMIN]
    )
    if authentication_result is not None:
        return authentication_result
    # Get template data from session
    template_data = views.parse_session(request)
    # Proceed with rest of the view
    appointment.parse_appointment_cancel(request, template_data)  # parse appointment cancelling
    template_data['events'] = appointment.parse_appointments(request)   # Build list of appointments
    return render(request, 'virtualclinic/appointment/calendar.html', template_data)


def update_view(request):
    # Authentication check
    authentication_result = views.authentication_check(
        request,
        [Account.ACCOUNT_PATIENT, Account.ACCOUNT_DOCTOR, Account.ACCOUNT_ADMIN],
        ['pk']
    )
    if authentication_result is not None:
        return authentication_result
    # Validation check. Make sure appointment exists for given pk
    pk = request.GET['pk']
    try:
        appointment = Appointment.objects.get(pk=pk)
    except Exception:
        request.session['alert_danger'] = "The requested appointment does not exist."
        return HttpResponseRedirect('/error/denied/')
    # Permission check: patients and doctors can only open their own appointments, admins any
    account = request.user.account
    if (account.role == Account.ACCOUNT_PATIENT and appointment.patient != account) or \
            (account.role == Account.ACCOUNT_DOCTOR and appointment.doctor != account):
        request.session['alert_danger'] = "You don't have permission to view that page."
        return HttpResponseRedirect('/error/denied/')
    # Doctors and admins can mark an active appointment as completed or cancelled, and reopen a
    # cancelled one. Patients can only edit active appointments. Completed appointments are final.
    can_set_status = account.role in [Account.ACCOUNT_DOCTOR, Account.ACCOUNT_ADMIN]
    can_edit = appointment.status == "Active" or (can_set_status and appointment.status == "Cancelled")
    # Get template data from session
    template_data = views.parse_session(
        request,
        {
            'form_button': "Update Appointment",
            'form_action': "?pk="+pk,
            'appointment': appointment,
            'can_edit': can_edit,
            'can_set_status': can_set_status,
        }
    )
    cutoff_locked = appointment.status == "Active" and booking.patient_is_locked_out(account, appointment)
    template_data['cutoff_locked'] = cutoff_locked
    template_data['cutoff_hours'] = booking.cutoff_hours()
    # Proceed with rest of the view
    if request.method == 'POST' and can_edit:
        form = AppointmentUpdateForm(request.POST, can_set_status=can_set_status,
                                     current_status=appointment.status)
        if form.is_valid():
            old_status = appointment.status
            try:
                if cutoff_locked and form.cleaned_data.get('slot'):
                    raise booking.BookingError(booking.cutoff_message())
                # Saves the changes; if a new slot was chosen it is reserved and the old one freed,
                # and a status change books or frees the slot. All in one transaction.
                update_appointment(appointment, form)
            except BookingError as error:
                template_data['alert_danger'] = str(error)
                appointment.refresh_from_db()   # drop any in-memory changes
                # Keep what the user typed but clear the slot so a stale slot can't be resubmitted
                data = request.POST.copy()
                data['slot'] = ''
                form = AppointmentUpdateForm(data, can_set_status=can_set_status,
                                             current_status=appointment.status)
            else:
                newly_cancelled = appointment.status == "Cancelled" and old_status != "Cancelled"
                if newly_cancelled:
                    logger.log(Action.ACTION_APPOINTMENT, 'Appointment cancelled', account)
                elif appointment.status == "Completed" and old_status != "Completed":
                    logger.log(Action.ACTION_APPOINTMENT, 'Appointment completed', account)   # shows in View Activity
                elif appointment.status == "Active" and old_status != "Active":
                    logger.log(Action.ACTION_APPOINTMENT, 'Appointment reopened', account)
                else:
                    logger.log(Action.ACTION_APPOINTMENT, 'Appointment Updated', account)
                template_data['alert_success'] = "The appointment has been updated!"
                # Show the saved values and forget the slot that was just used
                form = AppointmentUpdateForm(initial=AppointmentUpdateForm.initial_for(appointment),
                                             can_set_status=can_set_status,
                                             current_status=appointment.status)
                send = notifications.send_appointment_cancel if newly_cancelled else notifications.send_appointment_update
                if account.role == Account.ACCOUNT_PATIENT:
                    send(request, appointment, appointment.doctor)
                elif account.role == Account.ACCOUNT_DOCTOR:
                    send(request, appointment, appointment.patient)
                else:
                    send(request, appointment, appointment.patient)
                    send(request, appointment, appointment.doctor)
    else:
        form = AppointmentUpdateForm(initial=AppointmentUpdateForm.initial_for(appointment),
                                     can_set_status=can_set_status,
                                     current_status=appointment.status)
    template_data['form'] = form
    # The status may just have changed (e.g. completed), so work out again whether the form is still shown
    template_data['can_edit'] = appointment.status == "Active" or (can_set_status and appointment.status == "Cancelled")
    # Slots this appointment can be moved to: the free slots of the same doctor
    template_data['available_slots'] = ScheduleSlot.objects.filter(
        doctor=appointment.doctor, is_booked=False).order_by('date', 'start_time')
    return render(request, 'virtualclinic/appointment/update.html', template_data)

def create_view(request):
    # Authentication check
    authentication_result = views.authentication_check(
        request,
        [Account.ACCOUNT_PATIENT, Account.ACCOUNT_DOCTOR]
    )
    if authentication_result is not None:
        return authentication_result
    # Get template data from session
    template_data = views.parse_session(request, {'form_button':"Create"})
    # Proceed with rest of the view
    default = {}
    if request.user.account.role == Account.ACCOUNT_PATIENT:
        default['patient'] = request.user.account.pk
        if 'doctor' not in request.POST and request.user.account.profile.primaryCareDoctor is not None:
            default['doctor'] = request.user.account.profile.primaryCareDoctor.pk
    elif request.user.account.role == Account.ACCOUNT_DOCTOR:
        default['doctor'] = request.user.account.pk
    if 'hospital' not in request.POST and request.user.account.profile.prefHospital is not None:
        default['hospital'] = request.user.account.profile.prefHospital.pk
    request.POST._mutable = True
    request.POST.update(default)
    form = AppointmentForm(request.POST)
    if request.method == 'POST':
        if form.is_valid():
            appointment = form.generate()
            if Appointment.objects.filter(
                    Q(status="Active"),
                    Q(doctor=appointment.doctor) | Q(patient=appointment.patient),
                    Q(startTime__range=(appointment.startTime, appointment.endTime)) | Q(endTime__range=(appointment.startTime,appointment.endTime))).count():
                form.mark_error('startTime', 'this time conflicts with another appointment')
                form.mark_error('endTime', 'this time conflicts with another appointment')
            else:
                appointment.save()
                logger.log(Action.ACTION_APPOINTMENT, 'Appointment created', request.user.account)
                form = AppointmentForm(default)     # clean form when page is re displayed
                form._errors = {}
                request.session['alert_success'] = "Successfully created your appointment!"
                if request.user.account.role == Account.ACCOUNT_DOCTOR:
                    notifications.send_appointment_create(request,appointment,appointment.patient)
                elif request.user.account.role == Account.ACCOUNT_PATIENT:
                    notifications.send_appointment_create(request, appointment, appointment.doctor)
                else:
                    notifications.send_appointment_create(request, appointment, appointment.patient)
                    notifications.send_appointment_create(request, appointment, appointment.doctor)
                return HttpResponseRedirect('/appointment/list/')
    else:
        form._errors = {}
    if request.user.account.role == Account.ACCOUNT_PATIENT:
        form.disable_field('patient')
    elif request.user.account.role == Account.ACCOUNT_DOCTOR:
        form.disable_field('doctor')
    template_data['form'] = form
    return render(request, 'virtualclinic/appointment/create.html',template_data)

@login_required
def appointment_walkin_view(request):
    # Enforce staff/admin access check
    if request.user.account.role not in [Account.ACCOUNT_ADMIN, Account.ACCOUNT_DOCTOR]:
        return HttpResponseRedirect('/error/denied/')

    template_data = views.parse_session(request, {'form_button': "Create Walk-in Appointment"})

    if request.method == 'POST':
        form = WalkInAppointmentForm(request.POST)
        if form.is_valid():
            # Book the SELECTED patient into the selected slot. Validates the slot (exists, right
            # doctor, still free), reserves it and saves the appointment in one transaction.
            patient_account = form.cleaned_data['patient']
            try:
                book_appointment(form, form.cleaned_data['slot'], patient_account)
            except BookingError as error:
                template_data['alert_danger'] = str(error)
                # Keep what the user typed but clear the slot so a stale slot can't be resubmitted
                data = request.POST.copy()
                data['slot'] = ''
                form = WalkInAppointmentForm(data)
            else:
                request.session['alert_success'] = f"Appointment successfully scheduled for {patient_account}!"
                return HttpResponseRedirect('/appointment/list/')
    else:
        form = WalkInAppointmentForm()

    template_data['form'] = form
    template_data['available_slots'] = ScheduleSlot.objects.filter(is_booked=False).select_related('doctor__profile').order_by('date', 'start_time')
    
    # Updated template path to use your existing HTML file:
    return render(request, 'virtualclinic/create_appointment.html', template_data)


# ---------------------------------------------------------------------------------------------
# Reschedule, queue and printable slip
# ---------------------------------------------------------------------------------------------

def _appointment_for(account, pk):
    """The appointment `pk` if `account` may see it (patient: own, doctor: own, admin: any), else None."""
    appointment = Appointment.objects.select_related('doctor__profile', 'patient__profile', 'hospital').filter(
        pk=pk if str(pk).isdigit() else 0).first()
    if appointment is None:
        return None
    if account.role == Account.ACCOUNT_PATIENT and appointment.patient_id != account.pk:
        return None
    if account.role == Account.ACCOUNT_DOCTOR and appointment.doctor_id != account.pk:
        return None
    return appointment


def _denied(request, message="You don't have permission to view that page."):
    request.session['alert_danger'] = message
    return HttpResponseRedirect('/error/denied/')


def _safe_next(request, default='/appointment/list/'):
    target = request.POST.get('next') or default
    return target if url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()}) else default


def reschedule_view(request):
    """One-click reschedule: pick a new free time of the same doctor; the swap is atomic."""
    authentication_result = views.authentication_check(
        request, [Account.ACCOUNT_PATIENT, Account.ACCOUNT_DOCTOR, Account.ACCOUNT_ADMIN], ['pk'])
    if authentication_result is not None:
        return authentication_result
    account = request.user.account
    appointment = _appointment_for(account, request.GET['pk'])
    if appointment is None:
        return _denied(request)

    template_data = views.parse_session(request, {'appointment': appointment})
    if request.method == 'POST':
        try:
            appointment, old_start = booking.reschedule_appointment(appointment, request.POST.get('slot'), account)
        except booking.BookingError as error:
            template_data['alert_danger'] = str(error)
            appointment.refresh_from_db()
        else:
            logger.log(Action.ACTION_APPOINTMENT, 'Appointment rescheduled', account)
            notifications.send_appointment_reschedule(account, appointment, appointment.patient, old_start)
            notifications.send_appointment_reschedule(account, appointment, appointment.doctor, old_start)
            request.session['alert_success'] = "The appointment was moved to the new time."
            return HttpResponseRedirect('/appointment/list/')

    locked = appointment.status == "Active" and booking.patient_is_locked_out(account, appointment)
    template_data.update({
        'appointment': appointment,
        'cutoff_locked': locked,
        'cutoff_hours': booking.cutoff_hours(),
        'can_reschedule': (appointment.status == "Active" and not locked
                           and appointment.checkin_status == Appointment.CHECKIN_SCHEDULED),
        'available_slots': booking.free_future_slots(appointment.doctor),
    })
    return render(request, 'virtualclinic/appointment/reschedule.html', template_data)


def queue_action_view(request):
    """Doctor / admin moves a patient along the queue: Check In -> Start Consultation -> Complete (POST only)."""
    authentication_result = views.authentication_check(request, [Account.ACCOUNT_DOCTOR, Account.ACCOUNT_ADMIN])
    if authentication_result is not None:
        return authentication_result
    if request.method != 'POST':
        return HttpResponseRedirect('/appointment/list/')
    account = request.user.account
    appointment = _appointment_for(account, request.POST.get('pk', ''))
    if appointment is None:
        return _denied(request)
    try:
        appointment = queueing.advance_checkin(appointment, request.POST.get('action', ''), account)
    except queueing.QueueError as error:
        request.session['alert_danger'] = str(error)
    else:
        logger.log(Action.ACTION_APPOINTMENT, 'Queue: {0} is {1}'.format(
            appointment.queue_number, appointment.get_checkin_status_display())[:100], account)
        request.session['alert_success'] = "{0}: {1}.".format(
            appointment.queue_number, appointment.get_checkin_status_display())
    return HttpResponseRedirect(_safe_next(request))


def queue_card_view(request):
    """The 'Now Serving / Up Next' card as an HTML fragment (the dashboard refreshes it every few seconds)."""
    authentication_result = views.authentication_check(request, [Account.ACCOUNT_DOCTOR, Account.ACCOUNT_PATIENT])
    if authentication_result is not None:
        return authentication_result
    return render(request, 'virtualclinic/queue_card.html', {'queue_ctx': queueing.queue_context(request.user.account)})


def slip_view(request, pk):
    """Print-ready appointment slip. Patients see only their own, doctors their own patients', admins any."""
    authentication_result = views.authentication_check(
        request, [Account.ACCOUNT_PATIENT, Account.ACCOUNT_DOCTOR, Account.ACCOUNT_ADMIN])
    if authentication_result is not None:
        return authentication_result
    appointment = _appointment_for(request.user.account, pk)
    if appointment is None:
        return _denied(request)
    return render(request, 'virtualclinic/appointment/slip.html', {
        'appointment': appointment,
        'speciality': appointment.doctor.profile.speciality,
        'start': appointment.startTime,
        'cutoff_hours': booking.cutoff_hours(),
    })

