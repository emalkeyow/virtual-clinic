from datetime import time

from server import views
from server.models import Account, Action, Appointment, ScheduleSlot
from testing.test_schedule import ScheduleTestCase


class TestAppointmentStatusUpdate(ScheduleTestCase):
    """
    Doctors and admins can mark an Active booking Completed (final: logged, and its schedule slot
    is removed) or Cancelled (its slot is freed), and reopen a Cancelled booking.
    Patients cannot change the status.
    """

    def setUp(self):
        super(TestAppointmentStatusUpdate, self).setUp()
        self.slot1 = self._make_slot(self.doctor1, time(9, 0), time(9, 30), booked=True)
        self.slot2 = self._make_slot(self.doctor1, time(10, 0), time(10, 30))
        self.appointment = self._make_appointment(self.slot1)
        self.url = '/appointment/update/?pk=%d' % self.appointment.pk
        self.other_patient = views.register_user('patient2@test.com', 'pw-12345-pw', 'Pat', 'Two', Account.ACCOUNT_PATIENT)

    def _post(self, user, status=None, slot='', **overrides):
        data = {
            'description': 'Checkup',
            'symptom': self.symptom.pk,
            'hospital': self.hospital.pk,
            'appointment_type': 'Offline',
            'slot': slot,
        }
        if status is not None:
            data['status'] = status
        data.update(overrides)
        self.client.force_login(user)
        return self.client.post(self.url, data)

    def _state(self):
        """(appointment status, slot1 is_booked, slot2 is_booked); a deleted slot gives None."""
        self.appointment.refresh_from_db()
        slot1 = ScheduleSlot.objects.filter(pk=self.slot1.pk).first()
        slot2 = ScheduleSlot.objects.filter(pk=self.slot2.pk).first()
        return (self.appointment.status,
                slot1.is_booked if slot1 else None,
                slot2.is_booked if slot2 else None)

    def _cancel_directly(self):
        self.appointment.status = 'Cancelled'
        self.appointment.save()
        ScheduleSlot.objects.filter(pk=self.slot1.pk).update(is_booked=False)

    def _complete_directly(self):
        self.appointment.status = 'Completed'
        self.appointment.slot = None
        self.appointment.save()
        self.slot1.delete()

    # ---- who may open / change ----

    def test_staff_get_a_status_field_and_patients_do_not(self):
        self.client.force_login(self.doctor1)
        self.assertContains(self.client.get(self.url), 'name="status"')
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(self.url), 'name="status"')
        self.client.force_login(self.patient)
        self.assertNotContains(self.client.get(self.url), 'name="status"')

    def test_patient_cannot_change_the_status(self):
        self._post(self.patient, status='Cancelled')
        self.assertEqual(self._state(), ('Active', True, False))

    def test_other_users_cannot_open_the_appointment(self):
        for user in (self.other_patient, self.doctor2, self.lab):
            self.client.force_login(user)
            self.assertEqual(self.client.get(self.url)['Location'], '/error/denied/')
            self.client.post(self.url, {'description': 'Hacked', 'hospital': self.hospital.pk,
                                        'appointment_type': 'Offline', 'status': 'Cancelled'})
        self.assertEqual(self._state(), ('Active', True, False))
        self.assertEqual(self.appointment.description, 'Checkup')

    # ---- Active -> Completed ----

    def test_completing_removes_the_slot_and_keeps_the_appointment(self):
        response = self._post(self.doctor1, status='Completed')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'completed and can no longer be changed')
        self.assertEqual(self._state(), ('Completed', None, False))
        self.assertIsNone(self.appointment.slot)
        # the appointment keeps its date and time for the records
        self.assertIsNotNone(self.appointment.startTime)

    def test_completing_is_written_to_the_activity_log(self):
        self._post(self.doctor1, status='Completed')
        entries = Action.objects.filter(description='Appointment completed')
        self.assertEqual(entries.count(), 1)
        self.assertEqual(entries.get().account, self.doctor1.account)

    def test_admin_can_complete_too(self):
        self._post(self.admin, status='Completed')
        self.assertEqual(self._state(), ('Completed', None, False))

    def test_completing_with_a_new_time_is_rejected(self):
        response = self._post(self.doctor1, status='Completed', slot=self.slot2.pk)
        self.assertContains(response, 'Set the status to Active')
        self.assertEqual(self._state(), ('Active', True, False))

    def test_completing_an_appointment_without_a_slot_works(self):
        self.appointment.slot = None
        self.appointment.save()
        self._post(self.doctor1, status='Completed')
        self.assertEqual(self._state(), ('Completed', True, False))

    # ---- Completed is final ----

    def test_completed_appointment_cannot_be_changed_by_anyone(self):
        self._complete_directly()
        for user in (self.doctor1, self.admin, self.patient):
            self.client.force_login(user)
            response = self.client.get(self.url)
            self.assertContains(response, 'completed and can no longer be changed')
            self.assertNotContains(response, 'name="status"')
            self._post(user, status='Active', description='Changed')
        self.assertEqual(self._state()[0], 'Completed')
        self.assertEqual(self.appointment.description, 'Checkup')

    def test_completed_appointment_cannot_be_cancelled_from_the_list(self):
        self._complete_directly()
        self.client.force_login(self.admin)
        self.client.post('/appointment/list/', {'cancel': '', 'pk': self.appointment.pk})
        self.assertEqual(self._state()[0], 'Completed')

    # ---- Active -> Cancelled ----

    def test_admin_cancels_and_the_slot_is_freed(self):
        self._post(self.admin, status='Cancelled')
        self.assertEqual(self._state(), ('Cancelled', False, False))

    def test_cancelling_from_the_update_page_notifies_the_patient(self):
        from server.models import Notification
        self._post(self.doctor1, status='Cancelled')
        self.assertEqual(Notification.objects.filter(account=self.patient.account, message__startswith='Appointment cancelled').count(), 1)

    def test_keeping_the_status_changes_nothing_about_the_slot(self):
        self._post(self.doctor1, status='Active', description='New text')
        self.assertEqual(self._state(), ('Active', True, False))
        self.assertEqual(self.appointment.description, 'New text')

    # ---- Cancelled can be reopened ----

    def test_cancelled_appointment_can_be_opened_by_staff_with_only_active_or_cancelled(self):
        self._cancel_directly()
        self.client.force_login(self.admin)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="status"')
        self.assertNotContains(response, 'value="Completed"')

    def test_cancelled_can_be_reopened_and_books_its_slot_again(self):
        self._cancel_directly()
        self._post(self.doctor1, status='Active')
        self.assertEqual(self._state(), ('Active', True, False))
        self.assertEqual(self.appointment.slot, self.slot1)

    def test_cancelled_cannot_be_reopened_if_its_slot_was_taken(self):
        self._cancel_directly()
        ScheduleSlot.objects.filter(pk=self.slot1.pk).update(is_booked=True)   # booked by someone else
        response = self._post(self.doctor1, status='Active')
        self.assertContains(response, 'just been booked')
        self.assertEqual(self._state()[0], 'Cancelled')

    def test_cancelled_can_be_reopened_on_another_slot(self):
        self._cancel_directly()
        self._post(self.doctor1, status='Active', slot=self.slot2.pk)
        self.assertEqual(self._state(), ('Active', False, True))
        self.assertEqual(self.appointment.slot, self.slot2)

    def test_cancelled_without_a_slot_needs_a_new_time_to_reopen(self):
        self.appointment.status = 'Cancelled'
        self.appointment.slot = None
        self.appointment.save()
        response = self._post(self.doctor1, status='Active')
        self.assertContains(response, 'no time slot any more')
        self.assertEqual(self._state()[0], 'Cancelled')
        self._post(self.doctor1, status='Active', slot=self.slot2.pk)
        self.assertEqual(self._state()[0], 'Active')
        self.assertEqual(self.appointment.slot, self.slot2)

    def test_cancelled_cannot_be_marked_completed(self):
        self._cancel_directly()
        self._post(self.doctor1, status='Completed')
        self.assertEqual(self._state(), ('Cancelled', False, False))

    def test_reopening_with_another_doctors_slot_is_rejected(self):
        other = self._make_slot(self.doctor2, time(11, 0), time(11, 30))
        self._cancel_directly()
        response = self._post(self.doctor1, status='Active', slot=other.pk)
        self.assertContains(response, 'different doctor')
        self.assertEqual(self._state()[0], 'Cancelled')
        other.refresh_from_db()
        self.assertFalse(other.is_booked)

    # ---- the appointment list ----

    def test_staff_get_a_reopen_button_only_for_cancelled_rows(self):
        update_link = '/appointment/update/?pk=%d' % self.appointment.pk
        self._cancel_directly()
        self.client.force_login(self.doctor1)
        self.assertContains(self.client.get('/appointment/list/'), update_link)
        self.client.force_login(self.patient)
        self.assertNotContains(self.client.get('/appointment/list/'), update_link)
        self._complete_directly()
        self.client.force_login(self.doctor1)
        self.assertNotContains(self.client.get('/appointment/list/'), update_link)