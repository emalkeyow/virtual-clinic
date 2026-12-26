from django.shortcuts import render, get_object_or_404
from django.http import HttpResponseRedirect
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseRedirect, JsonResponse

from server.forms import LoginForm, AccountRegisterForm, AppointmentForm, WalkInAppointmentForm, ScheduleSlotForm, RecurringSlotForm, BlackoutForm
from server.models import Account, Action, Appointment, ScheduleSlot
from server import views
from server import logger
from server.booking import book_appointment, cutoff_hours, BookingError
from server.views_schedule import managed_slots, upcoming_blackouts
from django.db.models import Q


def setup_view(request):
    if Account.objects.all().count() > 0:
        request.session['alert_success'] = "Setup has already been completed."
        return HttpResponseRedirect('/')
    # Get template data from the session
    template_data = views.parse_session(request, {'form_button': "Register"})

    # Proceed with rest of the view
    if request.method == 'POST':
        form = AccountRegisterForm(request.POST)
        if form.is_valid():
            views.register_user(
                form.cleaned_data['email'],
                form.cleaned_data['password_first'],
                form.cleaned_data['firstname'],
                form.cleaned_data['lastname'],
                Account.ACCOUNT_ADMIN
            )
            user = authenticate(
                username=form.cleaned_data['email'].lower(),  # Make sure it's lowercase
                password=form.cleaned_data['password_first']
            )
            logger.log(Action.ACTION_ACCOUNT, "Account login", user.account)
            login(request, user)
            request.session['alert_success'] = "Successfully setup the Clinic Appointment System's primary admin account."
            return HttpResponseRedirect('/profile/')
    else:
        form = AccountRegisterForm()
    template_data['form'] = form
    return render(request, 'virtualclinic/setup.html', template_data)


def logout_view(request):
    if request.user.is_authenticated:
        # Only log the action if the user has an associated Account record
        if hasattr(request.user, 'account'):
            logger.log(Action.ACTION_ACCOUNT, "Account logout", request.user.account)

    # Django deletes the session on logout, so we need to preserve any alerts currently waiting to be displayed
    saved_data = {}
    if request.session.has_key('alert_success'):
        saved_data['alert_success'] = request.session['alert_success']
    else:
        saved_data['alert_success'] = "You have successfully logged out."

    if request.session.has_key('alert_danger'):
        saved_data['alert_danger'] = request.session['alert_danger']

    logout(request)

    if 'alert_success' in saved_data:
        request.session['alert_success'] = saved_data['alert_success']
    if 'alert_danger' in saved_data:
        request.session['alert_danger'] = saved_data['alert_danger']

    return HttpResponseRedirect('/')


def login_view(request):
    # Authentication check. Users currently logged in cannot view this page.
    if request.user.is_authenticated:
        return HttpResponseRedirect('/profile/')
    elif Account.objects.all().count() == 0:
        return HttpResponseRedirect('/setup/')
    
    # get template data from session
    template_data = views.parse_session(request, {'form_button': "Login"})
    
    # Proceed with the rest of view
    if request.method == 'POST':
        form = LoginForm(request.POST)
        if form.is_valid():
            user = authenticate(
                username=form.cleaned_data['email'].lower(),
                password=form.cleaned_data['password']
            )
            
            # Check if authentication was successful BEFORE querying Account model
            if user is not None:
                try:
                    userInfo = Account.objects.get(user=user)
                    if userInfo.archive == False:
                        login(request, user)
                        logger.log(Action.ACTION_ACCOUNT, "Account login", request.user.account)
                        request.session['alert_success'] = "Successfully logged into the Clinic Appointment System."
                        return HttpResponseRedirect('/profile/')
                    else:
                        request.session['alert_danger'] = "Account is archived! Please create a new account"
                        return HttpResponseRedirect('/register/')
                except Account.DoesNotExist:
                    request.session['alert_danger'] = "Account record not found."
            else:
                # Triggers when username/password doesn't match or account doesn't exist
                request.session['alert_danger'] = "Invalid email or password."
    else:
        form = LoginForm()
        
    template_data['form'] = form
    return render(request, 'virtualclinic/login.html', template_data)


def register_user(email, password, firstname, lastname, role, speciality=None):
    user = User.objects.create_user(username=email.lower(), email=email.lower(), password=password)
    # Authentication check. Users logged in cannot view this page.
    if request.user.is_authenticated:
        return HttpResponseRedirect('/profile/')
    elif Account.objects.all().count() == 0:
        return HttpResponseRedirect('/setup/')
    # Get template data from session
    template_data = views.parse_session(request, {'form_button': "Register"})
    # Proceed with rest of the view
    if request.method == 'POST':
        form = AccountRegisterForm(request.POST)
        if form.is_valid():
            views.register_user(
                form.cleaned_data['email'],
                form.cleaned_data['password_first'],
                form.cleaned_data['firstname'],
                form.cleaned_data['lastname'],
                Account.ACCOUNT_PATIENT
            )
            user = authenticate(
                username=form.cleaned_data['email'].lower(),
                password=form.cleaned_data['password_first']
            )
            logger.log(Action.ACTION_ACCOUNT, "Account Login", user.account)
            login(request, user)
            request.session['alert_success'] = "Successfully registered with the Clinic Appointment System."
            return HttpResponseRedirect('/profile/')
    else:
        form = AccountRegisterForm()
    template_data['form'] = form
    return render(request, 'virtualclinic/register.html', template_data)


def error_denied_view(request):
    # Authentication check
    authentication_result = views.authentication_check(request)
    if authentication_result is not None:
        return authentication_result
    # Get template data from session
    template_data = views.parse_session(request)
    # Proceed with rest of the view
    return render(request, 'virtualclinic/error/denied.html', template_data)

@login_required
def appointment_create_view(request):
    # Only patients (book for themselves) and doctors/admins (book for a chosen patient)
    authentication_result = views.authentication_check(
        request, [Account.ACCOUNT_PATIENT, Account.ACCOUNT_DOCTOR, Account.ACCOUNT_ADMIN])
    if authentication_result is not None:
        return authentication_result

    account = request.user.account
    is_staff = account.role in [Account.ACCOUNT_DOCTOR, Account.ACCOUNT_ADMIN]
    # Staff use the form that also has the "patient" field; patients book for themselves
    form_class = WalkInAppointmentForm if is_staff else AppointmentForm

    # Get template data from session
    template_data = views.parse_session(request, {'form_button': "Create Appointment"})

    # Doctors and admins also manage the schedule (add time slots) on this page
    slot_form = ScheduleSlotForm(account=account, prefix='newslot') if is_staff else None

    def fresh_form():
        initial = {}
        if account.role == Account.ACCOUNT_DOCTOR:
            initial['doctor'] = account.pk
        return form_class(initial=initial)

    if request.method == 'POST' and is_staff and request.POST.get('action') == 'add_slot':
        # The "Add Time Slot" form on this page
        slot_form = ScheduleSlotForm(request.POST, account=account, prefix='newslot')
        if slot_form.is_valid():
            slot = slot_form.save()
            logger.log(Action.ACTION_APPOINTMENT, 'Schedule slot created: {0}'.format(slot)[:100], account)
            request.session['alert_success'] = "Time slot added successfully!"
            return HttpResponseRedirect('/appointment/create/')
        form = fresh_form()
    elif request.method == 'POST':
        form = form_class(request.POST)
        if form.is_valid():
            patient_account = form.cleaned_data['patient'] if is_staff else account
            try:
                # Validates the slot (exists, right doctor, still free), reserves it and saves
                # the appointment in one transaction.
                book_appointment(form, form.cleaned_data['slot'], patient_account)
            except BookingError as error:
                template_data['alert_danger'] = str(error)
                # Keep what the user typed but clear the slot so a stale slot can't be resubmitted
                data = request.POST.copy()
                data['slot'] = ''
                form = form_class(data)
            else:
                if is_staff:
                    request.session['alert_success'] = "Appointment successfully scheduled for {0}!".format(patient_account)
                    return HttpResponseRedirect('/appointment/list/')
                request.session['alert_success'] = "Appointment successfully booked!"
                return HttpResponseRedirect('/profile/')
    else:
        form = fresh_form()

    from django.utils import timezone
    upcoming = Appointment.objects.filter(status="Active", startTime__gte=timezone.now())
    if account.role == Account.ACCOUNT_PATIENT:
        upcoming = upcoming.filter(patient=account)
    elif account.role == Account.ACCOUNT_DOCTOR:
        upcoming = upcoming.filter(doctor=account)
    template_data['cutoff_hours'] = cutoff_hours()
    template_data['upcoming'] = list(upcoming.select_related('doctor', 'patient').order_by('startTime')[:5])
    template_data['form'] = form
    template_data['available_slots'] = ScheduleSlot.objects.filter(is_booked=False).select_related('doctor__profile').order_by('date', 'start_time')
    if is_staff:
        template_data['slot_form'] = slot_form
        template_data['managed_slots'] = managed_slots(account)
        template_data['recurring_form'] = RecurringSlotForm(account=account, prefix='rec')
        template_data['blackout_form'] = BlackoutForm(account=account, prefix='off')
        template_data['blackouts'] = upcoming_blackouts(account)
    return render(request, 'virtualclinic/create_appointment.html', template_data)

@login_required
def calendar_events_view(request):
    user_account = request.user.account

    # Ensure query targets only the active account's appointments
    if user_account.role == Account.ACCOUNT_PATIENT:
        appointments = Appointment.objects.filter(patient=user_account)
    elif user_account.role == Account.ACCOUNT_DOCTOR:
        appointments = Appointment.objects.filter(doctor=user_account)
    else:
        appointments = Appointment.objects.all()

    # Format into JSON expected by FullCalendar
    events = []
    for appt in appointments:
        events.append({
            'title': f"{appt.symptom.name} - {appt.doctor}",
            'start': appt.startTime.isoformat(),
            'end': appt.endTime.isoformat(),
        })

    return JsonResponse(events, safe=False)
def register_view(request):
    # Authentication check. Users logged in cannot view this page.
    if request.user.is_authenticated:
        return HttpResponseRedirect('/profile/')
    elif Account.objects.all().count() == 0:
        return HttpResponseRedirect('/setup/')
    # Get template data from session
    template_data = views.parse_session(request, {'form_button': "Register"})
    # Proceed with rest of the view
    if request.method == 'POST':
        form = AccountRegisterForm(request.POST)
        if form.is_valid():
            views.register_user(
                form.cleaned_data['email'],
                form.cleaned_data['password_first'],
                form.cleaned_data['firstname'],
                form.cleaned_data['lastname'],
                Account.ACCOUNT_PATIENT
            )
            user = authenticate(
                username=form.cleaned_data['email'].lower(),
                password=form.cleaned_data['password_first']
            )
            logger.log(Action.ACTION_ACCOUNT, "Account Login", user.account)
            login(request, user)
            request.session['alert_success'] = "Successfully registered with the Clinic Appointment System."
            return HttpResponseRedirect('/profile/')
    else:
        form = AccountRegisterForm()
    template_data['form'] = form
    return render(request, 'virtualclinic/register.html', template_data)