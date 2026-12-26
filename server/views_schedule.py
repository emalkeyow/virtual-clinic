from django.db import transaction
from django.http import HttpResponseRedirect
from django.utils import timezone

from server import logger
from server import scheduling
from server import views
from server.forms import BlackoutForm, RecurringSlotForm
from server.models import Account, Action, Appointment, ScheduleBlackout, ScheduleSlot

SCHEDULE_ROLES = [Account.ACCOUNT_DOCTOR, Account.ACCOUNT_ADMIN]
# Scheduling lives on the Create Appointment page
CREATE_PAGE = '/appointment/create/'


def visible_slots(account):
    """Doctors see their own slots, admins see every slot."""
    slots = ScheduleSlot.objects.select_related('doctor__profile')
    if account.role == Account.ACCOUNT_DOCTOR:
        slots = slots.filter(doctor=account)
    return slots.order_by('date', 'start_time')


def managed_slots(account):
    """The slots shown in the 'Manage Schedule' table, each with .active_patient set (or None)."""
    slots = list(visible_slots(account))
    # One query for the patients of the active appointments, instead of one query per slot
    active = Appointment.objects.filter(slot__in=[s.pk for s in slots], status="Active").select_related('patient__profile')
    patient_by_slot = {a.slot_id: a.patient for a in active}
    for slot in slots:
        slot.active_patient = patient_by_slot.get(slot.pk)
    return slots


def delete_view(request):
    """Deletes one slot (POST only). A slot with an active appointment cannot be deleted."""
    authentication_result = views.authentication_check(request, SCHEDULE_ROLES)
    if authentication_result is not None:
        return authentication_result
    if request.method != 'POST':
        return HttpResponseRedirect(CREATE_PAGE)
    account = request.user.account

    try:
        slot_id = int(request.POST.get('pk', ''))
    except ValueError:
        request.session['alert_danger'] = "That time slot could not be found."
        return HttpResponseRedirect(CREATE_PAGE)

    with transaction.atomic():
        slot = visible_slots(account).filter(pk=slot_id).first()
        if slot is None:
            request.session['alert_danger'] = "That time slot could not be found."
            return HttpResponseRedirect(CREATE_PAGE)
        if Appointment.objects.filter(slot=slot, status="Active").exists():
            request.session['alert_danger'] = ("That time slot has an active appointment. "
                                               "Cancel the appointment first, then delete the slot.")
            return HttpResponseRedirect(CREATE_PAGE)
        description = 'Schedule slot deleted: {0}'.format(slot)
        slot.delete()
    logger.log(Action.ACTION_APPOINTMENT, description[:100], account)
    request.session['alert_success'] = "Time slot deleted."
    return HttpResponseRedirect(CREATE_PAGE)


def upcoming_blackouts(account):
    """Blocked-out days that are not over yet: a doctor sees their own, an admin sees all."""
    blackouts = ScheduleBlackout.objects.select_related('doctor__profile').filter(end_date__gte=timezone.localdate())
    if account.role == Account.ACCOUNT_DOCTOR:
        blackouts = blackouts.filter(doctor=account)
    return blackouts.order_by('start_date', 'pk')


def _errors_text(form):
    """The errors of an invalid form as one sentence, for the alert box."""
    parts = []
    for field, errors in form.errors.items():
        label = '' if field == '__all__' else (form.fields[field].label or field.replace('_', ' ')).capitalize() + ': '
        parts.extend(label + error for error in errors)
    return " ".join(parts)


def generate_view(request):
    """Creates many slots at once from the 'Generate recurring slots' form (POST only)."""
    authentication_result = views.authentication_check(request, SCHEDULE_ROLES)
    if authentication_result is not None:
        return authentication_result
    if request.method != 'POST':
        return HttpResponseRedirect(CREATE_PAGE)
    account = request.user.account
    form = RecurringSlotForm(request.POST, account=account, prefix='rec')
    if not form.is_valid():
        request.session['alert_danger'] = _errors_text(form)
        return HttpResponseRedirect(CREATE_PAGE)
    data = form.cleaned_data
    doctor = form.target_doctor()
    result = scheduling.generate_recurring_slots(
        doctor, data['start_date'], data['end_date'], data['weekdays'],
        data['start_time'], data['end_time'], data['duration'])
    logger.log(Action.ACTION_APPOINTMENT,
               'Recurring slots created for {0}: {1}'.format(doctor, result['created'])[:100], account)
    summary = scheduling.describe_generation(result)
    request.session['alert_success' if result['created'] else 'alert_danger'] = summary
    return HttpResponseRedirect(CREATE_PAGE)


def blackout_view(request):
    """Blocks out a day (or range): cancels its appointments, removes its free slots (POST only)."""
    authentication_result = views.authentication_check(request, SCHEDULE_ROLES)
    if authentication_result is not None:
        return authentication_result
    if request.method != 'POST':
        return HttpResponseRedirect(CREATE_PAGE)
    account = request.user.account
    form = BlackoutForm(request.POST, account=account, prefix='off')
    if not form.is_valid():
        request.session['alert_danger'] = _errors_text(form)
        return HttpResponseRedirect(CREATE_PAGE)
    data = form.cleaned_data
    outcome = scheduling.apply_blackout(form.target_doctor(), data['start_date'], data['end_date'],
                                        data['reason'], account)
    request.session['alert_success'] = (
        "Day off saved. {0} appointment(s) cancelled and their patients notified; "
        "{1} unused time slot(s) removed.".format(outcome['cancelled'], outcome['slots_removed']))
    return HttpResponseRedirect(CREATE_PAGE)


def blackout_delete_view(request):
    """Removes a block (POST only). Cancelled appointments stay cancelled; new slots must be added again."""
    authentication_result = views.authentication_check(request, SCHEDULE_ROLES)
    if authentication_result is not None:
        return authentication_result
    if request.method != 'POST':
        return HttpResponseRedirect(CREATE_PAGE)
    pk = request.POST.get('pk', '').strip()
    blackout = upcoming_blackouts(request.user.account).filter(pk=pk).first() if pk.isdigit() else None
    if blackout is None:
        request.session['alert_danger'] = "That blocked-out day could not be found."
        return HttpResponseRedirect(CREATE_PAGE)
    blackout.delete()
    request.session['alert_success'] = "Block removed. You can add time slots on those days again."
    return HttpResponseRedirect(CREATE_PAGE)

