from datetime import date, datetime, time, timedelta

from django.test import Client, TestCase
from django.utils import timezone

from server import views
from server.models import Account, Appointment, Hospital, Location, ScheduleSlot, Symptom


class TestSlotBooking(TestCase):
    """
    Booking an appointment must validate the ScheduleSlot (exists, belongs to the chosen doctor,
    not already booked), reserve it, and link it to the Appointment.
    """

    def setUp(self):
        self.client = Client()
        location = Location.objects.create(city='City', zip='1', state='State', address='Addr 1')
        self.hospital = Hospital.objects.create(name='Hospital One', phone='1234567890', location=location)
        self.symptom = Symptom.objects.create(name='Cough', description='Dry cough')

        self.patient1 = views.register_user('patient1@test.com', 'pw-12345-pw', 'Pat', 'One', Account.ACCOUNT_PATIENT)
        self.patient2 = views.register_user('patient2@test.com', 'pw-12345-pw', 'Pat', 'Two', Account.ACCOUNT_PATIENT)
        self.doctor1 = views.register_user('doctor1@test.com', 'pw-12345-pw', 'Doc', 'One', Account.ACCOUNT_DOCTOR)
        self.doctor2 = views.register_user('doctor2@test.com', 'pw-12345-pw', 'Doc', 'Two', Account.ACCOUNT_DOCTOR)

        self.slot = ScheduleSlot.objects.create(
            doctor=self.doctor1.account,
            date=date.today() + timedelta(days=1),
            start_time=time(9, 0),
            end_time=time(9, 30),
        )

    def _data(self, doctor=None, slot_id=None, **overrides):
        doctor = doctor or self.doctor1
        data = {
            'description': 'Checkup',
            'symptom': self.symptom.pk,
            'hospital': self.hospital.pk,
            'doctor': doctor.account.pk,
            'appointment_type': 'Offline',
            'slot': self.slot.pk if slot_id is None else slot_id,
        }
        data.update(overrides)
        return data

    # ---- patient booking: /appointment/create/ ----

    def test_patient_books_free_slot(self):
        self.client.force_login(self.patient1)
        response = self.client.post('/appointment/create/', self._data())
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], '/profile/')

        appointment = Appointment.objects.get(slot=self.slot)
        self.assertEqual(appointment.patient, self.patient1.account)
        self.assertEqual(appointment.doctor, self.doctor1.account)
        expected_start = timezone.make_aware(
            datetime.combine(self.slot.date, self.slot.start_time), timezone.get_current_timezone())
        self.assertEqual(appointment.startTime, expected_start)
        self.slot.refresh_from_db()
        self.assertTrue(self.slot.is_booked)

    def test_already_booked_slot_is_rejected(self):
        self.slot.is_booked = True
        self.slot.save()
        self.client.force_login(self.patient1)
        response = self.client.post('/appointment/create/', self._data())
        self.assertContains(response, 'just been booked')
        self.assertEqual(Appointment.objects.count(), 0)

    def test_slot_of_another_doctor_is_rejected(self):
        self.client.force_login(self.patient1)
        response = self.client.post('/appointment/create/', self._data(doctor=self.doctor2))
        self.assertContains(response, 'different doctor')
        self.assertEqual(Appointment.objects.count(), 0)
        self.slot.refresh_from_db()
        self.assertFalse(self.slot.is_booked)

    def test_unknown_slot_is_rejected(self):
        self.client.force_login(self.patient1)
        response = self.client.post('/appointment/create/', self._data(slot_id=999999))
        self.assertContains(response, 'does not exist')
        self.assertEqual(Appointment.objects.count(), 0)

    def test_second_patient_cannot_book_the_same_slot(self):
        self.client.force_login(self.patient1)
        self.assertEqual(self.client.post('/appointment/create/', self._data()).status_code, 302)
        self.client.force_login(self.patient2)
        response = self.client.post('/appointment/create/', self._data())
        self.assertContains(response, 'just been booked')
        self.assertEqual(Appointment.objects.filter(slot=self.slot).count(), 1)

    # ---- staff walk-in booking: /appointment/walkin/ ----

    def test_doctor_books_walkin_for_patient(self):
        self.client.force_login(self.doctor1)
        data = self._data(patient=self.patient1.account.pk)
        response = self.client.post('/appointment/walkin/', data)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], '/appointment/list/')
        appointment = Appointment.objects.get(slot=self.slot)
        self.assertEqual(appointment.patient, self.patient1.account)
        self.slot.refresh_from_db()
        self.assertTrue(self.slot.is_booked)

    def test_walkin_rejects_slot_of_another_doctor(self):
        self.client.force_login(self.doctor1)
        data = self._data(doctor=self.doctor2, patient=self.patient1.account.pk)
        response = self.client.post('/appointment/walkin/', data)
        self.assertContains(response, 'different doctor')
        self.assertEqual(Appointment.objects.count(), 0)