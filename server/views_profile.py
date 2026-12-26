from django.shortcuts import render
from django.contrib.auth import authenticate

from server.forms import PasswordForm, ProfileForm
from server.models import Action, Account, Notification
from django.utils import timezone
from server import appointment
from server import views
from server import logger
from server import queueing


def profile_view(request):
    # Authentication check
    authentication_result = views.authentication_check(request)
    if authentication_result is not None:
        return authentication_result
    # Get template data from session
    template_data = views.parse_session(request)
    # Proceed with rest of the view
    if request.user.account.role != Account.ACCOUNT_ADMIN:
        appointment.parse_appointment_cancel(request, template_data)   # Parse appointment cancelling
        template_data['events'] = appointment.parse_appointments(request)  # Build list of appointments
    else:
        template_data['total_logins'] = Action.objects.filter(description__icontains="Account login").count()
        template_data['total_logouts'] = Action.objects.filter(description__icontains="Account logout").count()
        template_data['total_appointments'] = Action.objects.filter(description__icontains="Appointment created").count()
        template_data['total_registered'] = Action.objects.filter(description__icontains="registered").count()
    template_data['queue_ctx'] = queueing.queue_context(request.user.account)   # Now Serving / Up Next card
    # Recent appointment notifications; showing them marks them as read
    unread = Notification.objects.filter(account=request.user.account, read=False)
    template_data['notifications'] = list(
        Notification.objects.filter(account=request.user.account).order_by('-sent_timestamp')[:10])
    unread.update(read=True, read_timestamp=timezone.now())
    return render(request, 'virtualclinic/profile.html', template_data)


def password_view(request):
    # Authentication check
    authentication_result = views.authentication_check(request)
    if authentication_result is not None: return authentication_result
    # Get template data from session
    template_data = views.parse_session(request,{'form_button':"Change password"})
    # Proceed with rest of the view
    if request.method == 'POST':
        form = PasswordForm(request.POST)
        if form.is_valid():
            user = authenticate(username=request.user.username, password=form.cleaned_data['password_current'])
            if user is None:
                form.mark_error('password_current','Incorrect Password')
            else:
                user = request.user
                user.set_password(form.cleaned_data['password_first'])
                user.save()
                logger.log(Action.ACTION_ACCOUNT,"Account password change",request.user.account)
                form = PasswordForm() # Clean the form when the page is redisplayed
                template_data['alert_success'] = "Your password has been changed"
    else:
        form = PasswordForm()
    template_data['form'] = form
    return render(request,'virtualclinic/profile/password.html',template_data)


def update_view(request):
    # Authentication check.
    authentication_result = views.authentication_check(request)
    if authentication_result is not None: return authentication_result
    # Get the template data from the session
    template_data = views.parse_session(request, {'form_button': "Update profile"})
    # Proceed with the rest of the view
    profile = request.user.account.profile
    if request.method == 'POST':
        if request.user.account.role != Account.ACCOUNT_PATIENT:
            form = ProfileForm(request.POST)
        else:
            form = ProfileForm(request.POST)
        if form.is_valid():
            form.assign(profile)
            profile.save()
            logger.log(Action.ACTION_ACCOUNT, "Account info updated", request.user.account)
            template_data['alert_success'] = "Your profile has been updated!"
    else:
        if request.user.account.role != Account.ACCOUNT_PATIENT:
            form = ProfileForm(profile.get_populated_fields())
        else:
            form = ProfileForm(profile.get_populated_fields())
    template_data['form'] = form
    return render(request, 'virtualclinic/profile/update.html', template_data)


def notifications_view(request):
    """Lists the user's appointment notifications (newest first); opening the page marks them read."""
    authentication_result = views.authentication_check(request)
    if authentication_result is not None:
        return authentication_result
    template_data = views.parse_session(request)
    notifications = list(Notification.objects.filter(account=request.user.account).order_by('-sent_timestamp')[:50])
    for n in notifications:
        n.was_unread = not n.read     # lets the template flag the ones that were new on arrival
    Notification.objects.filter(account=request.user.account, read=False).update(read=True, read_timestamp=timezone.now())
    template_data['notifications'] = notifications
    return render(request, 'virtualclinic/notifications.html', template_data)
