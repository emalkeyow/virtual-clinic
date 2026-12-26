from datetime import date, datetime, time, timedelta

from django.db import IntegrityError
from django.test import override_settings
from django.utils import timezone

from server import booking, queueing, scheduling
from server.models import Account, Appointment, Notification, ScheduleBlackout, ScheduleSlot
from testing.test_schedule import ScheduleTestCase

LIST = '/appointment/list/'
CREATE = '/appointment/create/'


class SoonMixin:
    """An appointment that starts in about an hour (inside the 2-hour cutoff)."""

    def _soon_appointment(self, minutes=60):
        start = timezone.now().replace(second=0, microsecond=0) + timedelta(minutes=minutes)
        slot = ScheduleSlot.objects.create(doctor=self.doctor1.account, date=start.date(),
                                           start_time=start.time(),
                                           end_time=(start + timedelta(minutes=30)).time(), is_booked=True)
        return Appointment.objects.create(
            doctor=self.doctor1.account, patient=self.patient.account, description='Soon',
            symptom=self.symptom, hospital=self.hospital, appointment_type='Offline',
            startTime=start, endTime=start + timedelta(minutes=30), slot=slot, status='Active')


class TestRecurringSlots(ScheduleTestCase):
    def _data(self, **kw):
        data = {'action': 'generate', 'rec-start_date': self.day.strftime('%Y-%m-%d'),
                'rec-end_date': (self.day + timedelta(days=13)).strftime('%Y-%m-%d'),
                'rec-weekdays': [str(d) for d in range(7)], 'rec-start_time': '09:00',
                'rec-end_time': '11:00', 'rec-duration': '30'}
        for k, v in kw.items():
            data['rec-' + k] = v
        return data

    def test_generator_creates_slots(self):
        result = scheduling.generate_recurring_slots(
            self.doctor1.account, self.day, self.day + timedelta(days=6), range(7),
            time(9, 0), time(11, 0), 30)
        self.assertEqual(result['created'], 7 * 4)
        self.assertEqual(ScheduleSlot.objects.filter(doctor=self.doctor1.account).count(), 28)

    def test_only_selected_weekdays(self):
        result = scheduling.generate_recurring_slots(
            self.doctor1.account, self.day, self.day + timedelta(days=6), [self.day.weekday()],
            time(9, 0), time(10, 0), 20)
        self.assertEqual(result['created'], 3)
        self.assertEqual({s.date for s in ScheduleSlot.objects.all()}, {self.day})

    def test_rerun_skips_overlaps(self):
        args = (self.doctor1.account, self.day, self.day, range(7), time(9, 0), time(11, 0), 30)
        scheduling.generate_recurring_slots(*args)
        again = scheduling.generate_recurring_slots(*args)
        self.assertEqual(again['created'], 0)
        self.assertEqual(again['skipped_overlap'], 4)
        self.assertEqual(ScheduleSlot.objects.count(), 4)

    def test_partial_overlap_with_existing_slot_is_skipped(self):
        self._make_slot(self.doctor1, time(9, 15), time(9, 45))
        result = scheduling.generate_recurring_slots(
            self.doctor1.account, self.day, self.day, range(7), time(9, 0), time(11, 0), 30)
        # 9:00-9:30 and 9:30-10:00 clash with 9:15-9:45
        self.assertEqual(result['skipped_overlap'], 2)
        self.assertEqual(result['created'], 2)

    def test_other_doctors_slots_do_not_block(self):
        self._make_slot(self.doctor2)
        result = scheduling.generate_recurring_slots(
            self.doctor1.account, self.day, self.day, range(7), time(9, 0), time(10, 0), 30)
        self.assertEqual(result['created'], 2)

    def test_past_slots_skipped(self):
        today = timezone.localdate()
        now = timezone.make_aware(datetime.combine(today, time(12, 0)))
        result = scheduling.generate_recurring_slots(
            self.doctor1.account, today, today, range(7), time(9, 0), time(14, 0), 60, now=now)
        self.assertEqual(result['skipped_past'], 3)
        self.assertEqual(result['created'], 2)

    def test_blackout_days_skipped(self):
        ScheduleBlackout.objects.create(doctor=self.doctor1.account, start_date=self.day, end_date=self.day)
        result = scheduling.generate_recurring_slots(
            self.doctor1.account, self.day, self.day, range(7), time(9, 0), time(10, 0), 30)
        self.assertEqual(result['created'], 0)
        self.assertEqual(result['skipped_blackout'], 2)

    def test_doctor_generates_via_view(self):
        self.client.force_login(self.doctor1)
        response = self.client.post('/schedule/generate/', self._data())
        self.assertEqual(response.status_code, 302)
        self.assertEqual(ScheduleSlot.objects.filter(doctor=self.doctor1.account).count(), 14 * 4)

    def test_doctor_cannot_target_another_doctor(self):
        self.client.force_login(self.doctor1)
        self.client.post('/schedule/generate/', self._data(doctor=self.doctor2.account.pk))
        self.assertFalse(ScheduleSlot.objects.filter(doctor=self.doctor2.account).exists())
        self.assertTrue(ScheduleSlot.objects.filter(doctor=self.doctor1.account).exists())

    def test_admin_generates_for_doctor(self):
        self.client.force_login(self.admin)
        self.client.post('/schedule/generate/', self._data(doctor=self.doctor2.account.pk))
        self.assertTrue(ScheduleSlot.objects.filter(doctor=self.doctor2.account).exists())
        self.assertFalse(ScheduleSlot.objects.filter(doctor=self.doctor1.account).exists())

    def test_patient_denied(self):
        self.client.force_login(self.patient)
        response = self.client.post('/schedule/generate/', self._data())
        self.assertEqual(response.status_code, 302)
        self.assertIn('/error/denied', response['Location'])
        self.assertEqual(ScheduleSlot.objects.count(), 0)

    def test_invalid_form_creates_nothing(self):
        self.client.force_login(self.doctor1)
        self.client.post('/schedule/generate/', self._data(end_time='08:00'))
        self.assertEqual(ScheduleSlot.objects.count(), 0)
        self.client.post('/schedule/generate/', self._data(weekdays=[]))
        self.assertEqual(ScheduleSlot.objects.count(), 0)


class TestBlackout(ScheduleTestCase):
    def test_blackout_cancels_and_notifies(self):
        booked = self._make_slot(self.doctor1, booked=True)
        appt = self._make_appointment(booked)
        free = self._make_slot(self.doctor1, time(10, 0), time(10, 30))
        other_day = ScheduleSlot.objects.create(doctor=self.doctor1.account, date=self.day + timedelta(days=5),
                                                start_time=time(9, 0), end_time=time(9, 30))
        other_doc = self._make_slot(self.doctor2)
        result = scheduling.apply_blackout(self.doctor1.account, self.day, self.day, 'Sick', self.doctor1.account)
        self.assertEqual(result['cancelled'], 1)
        appt.refresh_from_db()
        self.assertEqual(appt.status, 'Cancelled')
        self.assertEqual(appt.checkin_status, Appointment.CHECKIN_CANCELLED)
        self.assertFalse(ScheduleSlot.objects.filter(pk__in=[booked.pk, free.pk]).exists())
        self.assertTrue(ScheduleSlot.objects.filter(pk=other_day.pk).exists())
        self.assertTrue(ScheduleSlot.objects.filter(pk=other_doc.pk).exists())
        self.assertTrue(ScheduleBlackout.objects.filter(doctor=self.doctor1.account).exists())
        patient_notes = Notification.objects.filter(account=self.patient.account)
        self.assertEqual(patient_notes.count(), 1)
        self.assertIn('Sick', patient_notes.get().message)
        self.assertFalse(patient_notes.get().read)

    def test_every_patient_notified(self):
        s1 = self._make_slot(self.doctor1, booked=True)
        s2 = self._make_slot(self.doctor1, time(10, 0), time(10, 30), booked=True)
        other = views_register(self)
        self._make_appointment(s1)
        a2 = self._make_appointment(s2)
        a2.patient = other.account
        a2.save()
        scheduling.apply_blackout(self.doctor1.account, self.day, self.day, '', self.doctor1.account)
        self.assertEqual(Notification.objects.filter(account=self.patient.account).count(), 1)
        self.assertEqual(Notification.objects.filter(account=other.account).count(), 1)

    def test_completed_and_cancelled_untouched(self):
        s1 = self._make_slot(self.doctor1)
        done = self._make_appointment(s1, status='Completed')
        s1.delete()
        s2 = self._make_slot(self.doctor1, time(10, 0), time(10, 30))
        gone = self._make_appointment(s2, status='Cancelled')
        scheduling.apply_blackout(self.doctor1.account, self.day, self.day, '', self.doctor1.account)
        done.refresh_from_db()
        gone.refresh_from_db()
        self.assertEqual(done.status, 'Completed')
        self.assertEqual(gone.status, 'Cancelled')
        self.assertEqual(Notification.objects.filter(account=self.patient.account).count(), 0)

    def test_date_range(self):
        slots = [ScheduleSlot.objects.create(doctor=self.doctor1.account, date=self.day + timedelta(days=i),
                                             start_time=time(9, 0), end_time=time(9, 30)) for i in range(4)]
        scheduling.apply_blackout(self.doctor1.account, self.day, self.day + timedelta(days=2), '',
                                  self.doctor1.account)
        self.assertEqual(list(ScheduleSlot.objects.values_list('pk', flat=True)), [slots[3].pk])

    def test_admin_blackout_also_notifies_doctor(self):
        self._make_slot(self.doctor1)
        scheduling.apply_blackout(self.doctor1.account, self.day, self.day, '', self.admin.account)
        self.assertTrue(Notification.objects.filter(account=self.doctor1.account).exists())

    def test_blackout_view_doctor(self):
        slot = self._make_slot(self.doctor1, booked=True)
        appt = self._make_appointment(slot)
        self.client.force_login(self.doctor1)
        response = self.client.post('/schedule/blackout/', {
            'off-start_date': self.day.strftime('%Y-%m-%d'), 'off-end_date': '', 'off-reason': 'Day off'})
        self.assertEqual(response.status_code, 302)
        appt.refresh_from_db()
        self.assertEqual(appt.status, 'Cancelled')
        self.assertEqual(Notification.objects.filter(account=self.patient.account).count(), 1)

    def test_blackout_view_admin_on_behalf(self):
        slot = self._make_slot(self.doctor2, booked=True)
        appt = self._make_appointment(slot)
        self.client.force_login(self.admin)
        self.client.post('/schedule/blackout/', {
            'off-doctor': self.doctor2.account.pk, 'off-start_date': self.day.strftime('%Y-%m-%d'),
            'off-end_date': self.day.strftime('%Y-%m-%d'), 'off-reason': 'Emergency'})
        appt.refresh_from_db()
        self.assertEqual(appt.status, 'Cancelled')

    def test_patient_cannot_blackout(self):
        slot = self._make_slot(self.doctor1, booked=True)
        appt = self._make_appointment(slot)
        self.client.force_login(self.patient)
        response = self.client.post('/schedule/blackout/', {'off-start_date': self.day.strftime('%Y-%m-%d')})
        self.assertIn('/error/denied', response['Location'])
        appt.refresh_from_db()
        self.assertEqual(appt.status, 'Active')

    def test_single_slot_on_blackout_date_rejected(self):
        ScheduleBlackout.objects.create(doctor=self.doctor1.account, start_date=self.day, end_date=self.day)
        self.client.force_login(self.doctor1)
        self.client.post(CREATE, self._slot_data())
        self.assertEqual(ScheduleSlot.objects.count(), 0)

    def test_remove_blackout(self):
        b = ScheduleBlackout.objects.create(doctor=self.doctor1.account, start_date=self.day, end_date=self.day)
        self.client.force_login(self.doctor1)
        self.client.post('/schedule/blackout/delete/', {'pk': b.pk})
        self.assertFalse(ScheduleBlackout.objects.exists())


def views_register(test, email='patient2@test.com'):
    from server import views
    return views.register_user(email, 'pw-12345-pw', 'Pat', 'Two', Account.ACCOUNT_PATIENT)


class TestReschedule(SoonMixin, ScheduleTestCase):
    def setUp(self):
        super().setUp()
        self.old = self._make_slot(self.doctor1, booked=True)
        self.new = self._make_slot(self.doctor1, time(14, 0), time(14, 30))
        self.appt = self._make_appointment(self.old)

    def _post(self, slot, pk=None):
        return self.client.post('/appointment/reschedule/?pk={0}'.format(pk or self.appt.pk), {'slot': slot.pk})

    def test_patient_swap_is_atomic(self):
        self.client.force_login(self.patient)
        response = self._post(self.new)
        self.assertEqual(response.status_code, 302)
        self.old.refresh_from_db()
        self.new.refresh_from_db()
        self.appt.refresh_from_db()
        self.assertFalse(self.old.is_booked)
        self.assertTrue(self.new.is_booked)
        self.assertEqual(self.appt.slot, self.new)
        self.assertEqual(self.appt.startTime.astimezone(timezone.get_current_timezone()).time(), time(14, 0))
        self.assertEqual(self.appt.status, 'Active')

    def test_both_parties_notified(self):
        self.client.force_login(self.patient)
        self._post(self.new)
        self.assertEqual(Notification.objects.filter(account=self.patient.account).count(), 1)
        self.assertEqual(Notification.objects.filter(account=self.doctor1.account).count(), 1)

    def test_taken_slot_rejected_and_nothing_changes(self):
        self.new.is_booked = True
        self.new.save()
        self.client.force_login(self.patient)
        self._post(self.new)
        self.old.refresh_from_db()
        self.appt.refresh_from_db()
        self.assertTrue(self.old.is_booked)
        self.assertEqual(self.appt.slot, self.old)
        self.assertEqual(Notification.objects.count(), 0)

    def test_other_doctor_slot_rejected(self):
        foreign = self._make_slot(self.doctor2, time(15, 0), time(15, 30))
        self.client.force_login(self.patient)
        self._post(foreign)
        self.appt.refresh_from_db()
        self.assertEqual(self.appt.slot, self.old)
        foreign.refresh_from_db()
        self.assertFalse(foreign.is_booked)

    def test_other_patient_cannot_reschedule(self):
        other = views_register(self)
        self.client.force_login(other)
        response = self._post(self.new)
        self.assertIn('/error/denied', response['Location'])
        self.appt.refresh_from_db()
        self.assertEqual(self.appt.slot, self.old)

    def test_reschedule_page_lists_free_slots(self):
        self.client.force_login(self.patient)
        response = self.client.get('/appointment/reschedule/?pk={0}'.format(self.appt.pk))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context['available_slots']), [self.new])

    def test_patient_blocked_inside_cutoff(self):
        soon = self._soon_appointment(60)
        target = ScheduleSlot.objects.create(doctor=self.doctor1.account, date=self.day, start_time=time(16, 0),
                                             end_time=time(16, 30))
        self.client.force_login(self.patient)
        self._post(target, pk=soon.pk)
        soon.refresh_from_db()
        target.refresh_from_db()
        self.assertFalse(target.is_booked)
        self.assertTrue(soon.slot.is_booked)
        page = self.client.get('/appointment/reschedule/?pk={0}'.format(soon.pk))
        self.assertTrue(page.context['cutoff_locked'])
        self.assertContains(page, 'under 2 hour')

    def test_doctor_and_admin_allowed_inside_cutoff(self):
        for who in (self.doctor1, self.admin):
            soon = self._soon_appointment(60)
            target = ScheduleSlot.objects.create(doctor=self.doctor1.account, date=self.day,
                                                 start_time=time(16, 0), end_time=time(16, 30))
            self.client.force_login(who)
            self._post(target, pk=soon.pk)
            soon.refresh_from_db()
            self.assertEqual(soon.slot, target)
            self.client.logout()
            soon.delete()
            target.delete()

    def test_outside_cutoff_patient_allowed(self):
        later = self._soon_appointment(60 * 5)
        self.assertFalse(booking.within_cutoff(later))
        self.assertTrue(booking.within_cutoff(self._soon_appointment(60 * 2 - 1)))

    @override_settings(APPOINTMENT_CUTOFF_HOURS=6)
    def test_cutoff_is_configurable(self):
        appt = self._soon_appointment(60 * 5)
        self.assertTrue(booking.patient_is_locked_out(self.patient.account, appt))
        self.assertFalse(booking.patient_is_locked_out(self.doctor1.account, appt))

    def test_new_day_gets_new_token(self):
        self.assertEqual(self.appt.queue_number, 'Q-001')
        tomorrow = ScheduleSlot.objects.create(doctor=self.doctor1.account, date=self.day + timedelta(days=1),
                                               start_time=time(9, 0), end_time=time(9, 30))
        self.client.force_login(self.patient)
        self._post(tomorrow)
        self.appt.refresh_from_db()
        self.assertEqual(self.appt.queue_date, self.day + timedelta(days=1))
        self.assertEqual(self.appt.queue_number, 'Q-001')


class TestCancelCutoff(SoonMixin, ScheduleTestCase):
    def _cancel(self, appt):
        return self.client.post(LIST, {'cancel': '1', 'pk': appt.pk})

    def test_patient_blocked_inside_window(self):
        appt = self._soon_appointment(60)
        self.client.force_login(self.patient)
        response = self._cancel(appt)
        appt.refresh_from_db()
        self.assertEqual(appt.status, 'Active')
        self.assertTrue(appt.slot.is_booked)
        self.assertContains(response, 'hour')

    def test_patient_can_cancel_outside_window(self):
        appt = self._make_appointment(self._make_slot(self.doctor1, booked=True))
        slot = appt.slot
        self.client.force_login(self.patient)
        self._cancel(appt)
        appt.refresh_from_db()
        slot.refresh_from_db()
        self.assertEqual(appt.status, 'Cancelled')
        self.assertFalse(slot.is_booked)

    def test_doctor_and_admin_can_cancel_anytime(self):
        for who in (self.doctor1, self.admin):
            appt = self._soon_appointment(30)
            slot = appt.slot
            self.client.force_login(who)
            self._cancel(appt)
            appt.refresh_from_db()
            slot.refresh_from_db()
            self.assertEqual(appt.status, 'Cancelled')
            self.assertFalse(slot.is_booked)
            self.client.logout()

    def test_list_shows_cutoff_message_to_patient(self):
        self._soon_appointment(60)
        self.client.force_login(self.patient)
        response = self.client.get(LIST)
        self.assertContains(response, 'under 2 hour')


class TestQueue(ScheduleTestCase):
    def _appt(self, doctor=None, start=time(9, 0), end=time(9, 30), day_offset=0):
        doctor = doctor or self.doctor1
        slot = ScheduleSlot.objects.create(doctor=doctor.account, date=self.day + timedelta(days=day_offset),
                                           start_time=start, end_time=end, is_booked=True)
        return self._make_appointment(slot)

    def test_tokens_per_doctor_per_day(self):
        a = self._appt()
        b = self._appt(start=time(10, 0), end=time(10, 30))
        c = self._appt(self.doctor2)
        d = self._appt(day_offset=1)
        self.assertEqual([a.queue_number, b.queue_number, c.queue_number, d.queue_number],
                         ['Q-001', 'Q-002', 'Q-001', 'Q-001'])
        self.assertEqual(a.checkin_status, Appointment.CHECKIN_SCHEDULED)
        self.assertEqual(a.reference_code, 'APT-{0:06d}'.format(a.pk))

    def test_number_not_reused_after_cancel(self):
        a = self._appt()
        booking.cancel_appointment(a)
        b = self._appt(start=time(10, 0), end=time(10, 30))
        self.assertEqual(b.queue_number, 'Q-002')

    def test_unique_constraint(self):
        a = self._appt()
        b = self._appt(start=time(10, 0), end=time(10, 30))
        with self.assertRaises(IntegrityError):
            Appointment.objects.filter(pk=b.pk).update(queue_number=a.queue_number)

    def _book(self, who, url, slot, **extra):
        data = {'description': 'Checkup', 'symptom': self.symptom.pk, 'hospital': self.hospital.pk,
                'doctor': self.doctor1.account.pk, 'appointment_type': 'Offline', 'slot': slot.pk}
        data.update(extra)
        self.client.force_login(who)
        response = self.client.post(url, data)
        self.client.logout()
        return response

    def test_online_and_walk_in_bookings_get_tokens(self):
        s1 = self._make_slot(self.doctor1)
        s2 = self._make_slot(self.doctor1, time(10, 0), time(10, 30))
        self._book(self.patient, '/appointment/create/', s1)
        self._book(self.admin, '/appointment/walkin/', s2, patient=self.patient.account.pk)
        tokens = sorted(Appointment.objects.values_list('queue_number', flat=True))
        self.assertEqual(tokens, ['Q-001', 'Q-002'])

    def test_status_flow(self):
        appt = self._appt()
        slot = appt.slot
        for action, expected in (('check_in', Appointment.CHECKIN_WAITING),
                                 ('start', Appointment.CHECKIN_IN_CONSULTATION),
                                 ('complete', Appointment.CHECKIN_COMPLETED)):
            appt = queueing.advance_checkin(appt, action, self.doctor1.account)
            self.assertEqual(appt.checkin_status, expected)
        self.assertEqual(appt.status, 'Completed')
        self.assertFalse(ScheduleSlot.objects.filter(pk=slot.pk).exists())

    def test_invalid_transitions(self):
        appt = self._appt()
        for action in ('start', 'complete', 'bogus'):
            with self.assertRaises(queueing.QueueError):
                queueing.advance_checkin(appt, action, self.doctor1.account)
        queueing.advance_checkin(appt, 'check_in', self.doctor1.account)
        with self.assertRaises(queueing.QueueError):
            queueing.advance_checkin(appt, 'check_in', self.doctor1.account)
        booking.cancel_appointment(appt)
        appt.refresh_from_db()
        with self.assertRaises(queueing.QueueError):
            queueing.advance_checkin(appt, 'start', self.doctor1.account)

    def test_cancel_sets_checkin_cancelled(self):
        appt = self._appt()
        booking.cancel_appointment(appt)
        appt.refresh_from_db()
        self.assertEqual(appt.checkin_status, Appointment.CHECKIN_CANCELLED)

    def test_checked_in_patient_cannot_reschedule(self):
        appt = self._appt()
        queueing.advance_checkin(appt, 'check_in', self.doctor1.account)
        new = self._make_slot(self.doctor1, time(15, 0), time(15, 30))
        with self.assertRaises(booking.BookingError):
            booking.reschedule_appointment(appt, new.pk, self.doctor1.account)

    def _advance(self, who, appt, action):
        self.client.force_login(who)
        response = self.client.post('/appointment/queue/', {'pk': appt.pk, 'action': action})
        self.client.logout()
        return response

    def test_doctor_and_admin_advance_via_view(self):
        appt = self._appt()
        self._advance(self.doctor1, appt, 'check_in')
        appt.refresh_from_db()
        self.assertEqual(appt.checkin_status, Appointment.CHECKIN_WAITING)
        self._advance(self.admin, appt, 'start')
        appt.refresh_from_db()
        self.assertEqual(appt.checkin_status, Appointment.CHECKIN_IN_CONSULTATION)

    def test_patient_and_other_doctor_cannot_advance(self):
        appt = self._appt()
        response = self._advance(self.patient, appt, 'check_in')
        self.assertIn('/error/denied', response['Location'])
        response = self._advance(self.doctor2, appt, 'check_in')
        self.assertIn('/error/denied', response['Location'])
        appt.refresh_from_db()
        self.assertEqual(appt.checkin_status, Appointment.CHECKIN_SCHEDULED)

    def test_queue_notifications(self):
        appt = self._appt()
        queueing.advance_checkin(appt, 'check_in', self.doctor1.account)
        self.assertEqual(Notification.objects.filter(account=self.patient.account).count(), 1)
        queueing.advance_checkin(appt, 'start', self.doctor1.account)
        self.assertEqual(Notification.objects.filter(account=self.patient.account).count(), 2)

    def test_doctor_queue_summary(self):
        today = timezone.localdate()
        self.day = today
        start = timezone.now()
        a = self._appt()
        b = self._appt(start=time(10, 0), end=time(10, 30))
        queueing.advance_checkin(a, 'check_in', self.doctor1.account)
        queueing.advance_checkin(a, 'start', self.doctor1.account)
        summary = queueing.doctor_queue(self.doctor1.account, today)
        self.assertEqual(summary['now_serving'].pk, a.pk)
        self.assertEqual(summary['total_today'], 2)
        self.assertEqual(summary['up_next'].pk, b.pk)

    def test_queue_card_visibility(self):
        self.day = timezone.localdate()
        self._appt()
        for who, expect in ((self.doctor1, 200), (self.patient, 200)):
            self.client.force_login(who)
            self.assertEqual(self.client.get('/appointment/queue/card/').status_code, expect)
            self.client.logout()
        self.client.force_login(self.admin)
        self.assertIn('/error/denied', self.client.get('/appointment/queue/card/')['Location'])

    def test_dashboard_shows_queue_card(self):
        self.day = timezone.localdate()
        a = self._appt()
        self.client.force_login(self.patient)
        self.assertContains(self.client.get('/profile/'), a.queue_number)
        self.client.logout()
        self.client.force_login(self.doctor1)
        self.assertContains(self.client.get('/profile/'), 'Now serving')


class TestSlip(ScheduleTestCase):
    def setUp(self):
        super().setUp()
        self.appt = self._make_appointment(self._make_slot(self.doctor1, booked=True))
        self.url = '/appointment/{0}/slip/'.format(self.appt.pk)

    def test_owner_sees_slip(self):
        self.client.force_login(self.patient)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Q-001')
        self.assertContains(response, self.appt.reference_code)
        self.assertContains(response, 'window.print()')
        self.assertContains(response, '@media print')
        self.assertContains(response, 'Pat')
        self.assertContains(response, 'Doc')

    def test_doctor_and_admin_see_slip(self):
        for who in (self.doctor1, self.admin):
            self.client.force_login(who)
            self.assertEqual(self.client.get(self.url).status_code, 200)
            self.client.logout()

    def test_unauthorized_users_denied(self):
        other = views_register(self)
        for who in (other, self.doctor2, self.lab):
            self.client.force_login(who)
            response = self.client.get(self.url)
            self.assertEqual(response.status_code, 302)
            self.assertIn('/error/denied', response['Location'])
            self.client.logout()

    def test_anonymous_redirected(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertNotIn('Q-001', response.content.decode())

    def test_no_pdf_libraries(self):
        import os
        from django.conf import settings
        text = open(os.path.join(settings.BASE_DIR, 'requirements.txt')).read().lower()
        for lib in ('xhtml2pdf', 'reportlab', 'pypdf2'):
            self.assertNotIn(lib, text)


class TestRegionAndPhone(ScheduleTestCase):
    def _hospital_data(self, **kw):
        data = {'city': 'Manila', 'zip': '1000', 'state': 'NCR', 'address': '1 Rizal St',
                'name': 'Clinic X', 'phone': '639171234567'}
        data.update(kw)
        return data

    def test_hospital_form_labels_state_as_region(self):
        from server.forms import HospitalForm
        self.assertEqual(HospitalForm()['state'].label, 'Region')

    def test_hospital_phone_accepts_12_digits_not_13(self):
        from server.forms import HospitalForm
        self.assertTrue(HospitalForm(self._hospital_data()).is_valid())
        self.assertTrue(HospitalForm(self._hospital_data(phone='09171234567')).is_valid())
        self.assertFalse(HospitalForm(self._hospital_data(phone='6391712345678')).is_valid())

    def test_profile_phone_accepts_12_digits(self):
        from server.forms import ProfileForm
        self.assertEqual(ProfileForm().fields['phone'].max_length, 12)
