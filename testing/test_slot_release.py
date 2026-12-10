from datetime import date, datetime, time, timedelta

from django.test import Client, TestCase
from django.utils import timezone

from server import views
from server.models import Account, Appointment, Hospital, Location, ScheduleSlot, Symptom


class SlotTestCase(TestCase):
    """Shared fixtures: two patients, two doctors, three slots and one booked appointment."""

    def setUp(self):
        self.client = Client()
        location = Location.objects.create(city='City', zip='1', state='State', address='Addr 1')
        self.hospital = Hospital.objects.create(name='Hospital One', phone='1234567890', location=location)
        self.symptom = Symptom.objects.create(name='Cough', description='Dry cough')

        self.patient1 = views.register_user('patient1@test.com', 'pw-12345-pw', 'Pat', 'One', Account.ACCOUNT_PATIENT)
        self.patient2 = views.register_user('patient2@test.com', 'pw-12345-pw', 'Pat', 'Two', Account.ACCOUNT_PATIENT)
        self.doctor1 = views.register_user('doctor1@test.com', 'pw-12345-pw', 'Doc', 'One', Account.ACCOUNT_DOCTOR)
        self.doctor2 = views.register_user('doctor2@test.com', 'pw-12345-pw', 'Doc', 'Two', Account.ACCOUNT_DOCTOR)

        day = date.today() + timedelta(days=1)
        self.slot1 = ScheduleSlot.objects.create(doctor=self.doctor1.account, date=day,
                                                 start_time=time(9, 0), end_time=time(9, 30))
        self.slot2 = ScheduleSlot.objects.create(doctor=self.doctor1.account, date=day,
                                                 start_time=time(10, 0), end_time=time(10, 30))
        self.other_doctor_slot = ScheduleSlot.objects.create(doctor=self.doctor2.account, date=day,
                                                             start_time=time(11, 0), end_time=time(11, 30))

        # patient1 books slot1 with doctor1 through the real booking page
        self.client.force_login(self.patient1)
        response = self.client.post('/appointment/create/', self._booking_data(self.slot1))
        assert response.status_code == 302, "setup booking failed"
        self.appointment = Appointment.objects.get(slot=self.slot1)
        self.update_url = '/appointment/update/?pk=%d' % self.appointment.pk

    def _booking_data(self, slot, doctor=None):
        doctor = doctor or self.doctor1
        return {
            'description': 'Checkup',
            'symptom': self.symptom.pk,
            'hospital': self.hospital.pk,
            'doctor': doctor.account.pk,
            'appointment_type': 'Offline',
            'slot': slot.pk,
        }

    def _update_data(self, slot_id='', **overrides):
        data = {
            'description': 'Checkup',
            'symptom': self.symptom.pk,
            'hospital': self.hospital.pk,
            'appointment_type': 'Offline',
            'slot': slot_id,
        }
        data.update(overrides)
        return data

    def _slot_is_booked(self, slot):
        slot.refresh_from_db()
        return slot.is_booked

    def _cancel(self, user, appointment=None):
        self.client.force_login(user)
        appointment = appointment or self.appointment
        return self.client.post('/appointment/list/', {'cancel': '', 'pk': appointment.pk})


class TestCancelFreesSlot(SlotTestCase):
    """Cancelling an appointment must release its slot."""

    def test_booking_is_linked_to_slot_and_reserves_it(self):
        self.assertEqual(self.appointment.slot, self.slot1)
        self.assertTrue(self._slot_is_booked(self.slot1))

    def test_patient_cancel_frees_slot(self):
        response = self._cancel(self.patient1)
        self.assertEqual(response.status_code, 200)
        self.appointment.refresh_from_db()
        self.assertEqual(self.appointment.status, 'Cancelled')
        self.assertFalse(self._slot_is_booked(self.slot1))

    def test_doctor_cancel_frees_slot(self):
        self._cancel(self.doctor1)
        self.appointment.refresh_from_db()
        self.assertEqual(self.appointment.status, 'Cancelled')
        self.assertFalse(self._slot_is_booked(self.slot1))

    def test_freed_slot_can_be_booked_again(self):
        self._cancel(self.patient1)
        self.client.force_login(self.patient2)
        response = self.client.post('/appointment/create/', self._booking_data(self.slot1))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Appointment.objects.filter(slot=self.slot1, status='Active').count(), 1)
        self.assertTrue(self._slot_is_booked(self.slot1))

    def test_other_patient_cannot_cancel_and_slot_stays_booked(self):
        self._cancel(self.patient2)
        self.appointment.refresh_from_db()
        self.assertEqual(self.appointment.status, 'Active')
        self.assertTrue(self._slot_is_booked(self.slot1))

    def test_cancelling_twice_does_not_free_a_slot_booked_by_someone_else(self):
        self._cancel(self.patient1)
        self.client.force_login(self.patient2)
        self.client.post('/appointment/create/', self._booking_data(self.slot1))
        # patient1 cancels the same (already cancelled) appointment again
        self._cancel(self.patient1)
        self.assertTrue(self._slot_is_booked(self.slot1))


class TestReschedule(SlotTestCase):
    """The update page can move an appointment to another slot of the same doctor."""

    def test_update_page_lists_free_slots_of_the_same_doctor_only(self):
        self.client.force_login(self.patient1)
        response = self.client.get(self.update_url)
        self.assertEqual(response.status_code, 200)
        slots = list(response.context['available_slots'])
        self.assertEqual(slots, [self.slot2])

    def test_reschedule_moves_slot_and_times(self):
        self.client.force_login(self.patient1)
        response = self.client.post(self.update_url, self._update_data(self.slot2.pk))
        self.assertEqual(response.status_code, 200)
        self.appointment.refresh_from_db()
        self.assertEqual(self.appointment.slot, self.slot2)
        expected_start = timezone.make_aware(
            datetime.combine(self.slot2.date, self.slot2.start_time), timezone.get_current_timezone())
        self.assertEqual(self.appointment.startTime, expected_start)
        self.assertFalse(self._slot_is_booked(self.slot1))   # old slot freed
        self.assertTrue(self._slot_is_booked(self.slot2))    # new slot reserved

    def test_old_slot_can_be_booked_by_someone_else_after_reschedule(self):
        self.client.force_login(self.patient1)
        self.client.post(self.update_url, self._update_data(self.slot2.pk))
        self.client.force_login(self.patient2)
        response = self.client.post('/appointment/create/', self._booking_data(self.slot1))
        self.assertEqual(response.status_code, 302)

    def test_reschedule_to_booked_slot_is_rejected_and_nothing_changes(self):
        self.slot2.is_booked = True
        self.slot2.save()
        self.client.force_login(self.patient1)
        response = self.client.post(self.update_url, self._update_data(self.slot2.pk, description='Changed'))
        self.assertContains(response, 'just been booked')
        self.appointment.refresh_from_db()
        self.assertEqual(self.appointment.slot, self.slot1)
        self.assertEqual(self.appointment.description, 'Checkup')   # other edits are not saved either
        self.assertTrue(self._slot_is_booked(self.slot1))

    def test_reschedule_to_other_doctors_slot_is_rejected(self):
        self.client.force_login(self.patient1)
        response = self.client.post(self.update_url, self._update_data(self.other_doctor_slot.pk))
        self.assertContains(response, 'different doctor')
        self.appointment.refresh_from_db()
        self.assertEqual(self.appointment.slot, self.slot1)
        self.assertFalse(self._slot_is_booked(self.other_doctor_slot))

    def test_reschedule_to_unknown_slot_is_rejected(self):
        self.client.force_login(self.patient1)
        response = self.client.post(self.update_url, self._update_data(999999))
        self.assertContains(response, 'does not exist')
        self.appointment.refresh_from_db()
        self.assertEqual(self.appointment.slot, self.slot1)

    def test_update_without_slot_keeps_current_slot(self):
        self.client.force_login(self.patient1)
        self.client.post(self.update_url, self._update_data('', description='Changed'))
        self.appointment.refresh_from_db()
        self.assertEqual(self.appointment.description, 'Changed')
        self.assertEqual(self.appointment.slot, self.slot1)
        self.assertTrue(self._slot_is_booked(self.slot1))

    def test_choosing_the_current_slot_changes_nothing(self):
        self.client.force_login(self.patient1)
        self.client.post(self.update_url, self._update_data(self.slot1.pk))
        self.appointment.refresh_from_db()
        self.assertEqual(self.appointment.slot, self.slot1)
        self.assertTrue(self._slot_is_booked(self.slot1))

    def test_doctor_can_reschedule_too(self):
        self.client.force_login(self.doctor1)
        self.client.post(self.update_url, self._update_data(self.slot2.pk))
        self.appointment.refresh_from_db()
        self.assertEqual(self.appointment.slot, self.slot2)