from django.db import transaction
from django.http import HttpResponseRedirect

from server import logger
from server import views
from server.models import Account, Action, Appointment, ScheduleSlot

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