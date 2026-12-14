from datetime import date, time, timedelta

from django.conf import settings
from django.contrib import admin
from django.test import Client, TestCase
from django.utils.module_loading import import_string

from server import views
from server.models import Account, Appointment, Hospital, Location, ScheduleSlot, Symptom


class ScheduleTestCase(TestCase):
    """Shared fixtures: a patient, two doctors, an admin and a lab user."""

    def setUp(self):
        self.client = Client()
        location = Location.objects.create(city='City', zip='1', state='State', address='Addr 1')
        self.hospital = Hospital.objects.create(name='Hospital One', phone='1234567890', location=location)
        self.symptom = Symptom.objects.create(name='Cough', description='Dry cough')

        self.patient = views.register_user('patient1@test.com', 'pw-12345-pw', 'Pat', 'One', Account.ACCOUNT_PATIENT)
        self.doctor1 = views.register_user('doctor1@test.com', 'pw-12345-pw', 'Doc', 'One', Account.ACCOUNT_DOCTOR)
        self.doctor2 = views.register_user('doctor2@test.com', 'pw-12345-pw', 'Doc', 'Two', Account.ACCOUNT_DOCTOR)
        self.admin = views.register_user('admin1@test.com', 'pw-12345-pw', 'Ad', 'Min', Account.ACCOUNT_ADMIN)
        self.lab = views.register_user('lab1@test.com', 'pw-12345-pw', 'La', 'Bo', Account.ACCOUNT_LAB)

        self.day = date.today() + timedelta(days=3)

    def _slot_data(self, **overrides):
        """POST data of the 'Add Time Slot' form on /appointment/create/ (fields are prefixed 'newslot-')."""
        data = {'action': 'add_slot', 'newslot-date': self.day.strftime('%Y-%m-%d'),
                'newslot-start_time': '09:00', 'newslot-end_time': '09:30'}
        for key, value in overrides.items():
            data['newslot-' + key] = value
        return data

    def _make_slot(self, doctor, start=time(9, 0), end=time(9, 30), booked=False):
        return ScheduleSlot.objects.create(doctor=doctor.account, date=self.day, start_time=start,
                                           end_time=end, is_booked=booked)

    def _make_appointment(self, slot, status="Active"):
        from datetime import datetime
        from django.utils import timezone
        tz = timezone.get_current_timezone()
        return Appointment.objects.create(
            doctor=slot.doctor, patient=self.patient.account, description='Checkup',
            symptom=self.symptom, hospital=self.hospital, appointment_type='Offline',
            startTime=timezone.make_aware(datetime.combine(slot.date, slot.start_time), tz),
            endTime=timezone.make_aware(datetime.combine(slot.date, slot.end_time), tz),
            slot=slot, status=status)


class TestDjangoAdminSetup(ScheduleTestCase):
    def test_static_storage_can_be_loaded(self):
        # This was 'whitenoise.django....', a module that no longer exists, so /admin/ crashed.
        import_string(settings.STATICFILES_STORAGE)

    def test_schedule_slot_is_not_managed_in_django_admin(self):
        self.assertFalse(admin.site.is_registered(ScheduleSlot))


CREATE = '/appointment/create/'


class TestScheduleCreate(ScheduleTestCase):
    """Time slots are added on the Create Appointment page."""

    def test_doctor_creates_own_slot(self):
        self.client.force_login(self.doctor1)
        response = self.client.post(CREATE, self._slot_data())
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], CREATE)
        slot = ScheduleSlot.objects.get()
        self.assertEqual(slot.doctor, self.doctor1.account)
        self.assertEqual(slot.start_time, time(9, 0))
        self.assertEqual(slot.end_time, time(9, 30))
        self.assertFalse(slot.is_booked)
        self.assertEqual(Appointment.objects.count(), 0)

    def test_doctor_cannot_create_slot_for_another_doctor(self):
        self.client.force_login(self.doctor1)
        self.client.post(CREATE, self._slot_data(doctor=self.doctor2.account.pk))
        self.assertEqual(ScheduleSlot.objects.get().doctor, self.doctor1.account)

    def test_admin_creates_slot_for_a_doctor(self):
        self.client.force_login(self.admin)
        response = self.client.post(CREATE, self._slot_data(doctor=self.doctor2.account.pk))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(ScheduleSlot.objects.get().doctor, self.doctor2.account)

    def test_admin_must_choose_a_doctor(self):
        self.client.force_login(self.admin)
        response = self.client.post(CREATE, self._slot_data())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(ScheduleSlot.objects.count(), 0)

    def test_patient_cannot_add_slots(self):
        self.client.force_login(self.patient)
        self.client.post(CREATE, self._slot_data())
        self.assertEqual(ScheduleSlot.objects.count(), 0)

    def test_lab_is_denied(self):
        self.client.force_login(self.lab)
        self.assertEqual(self.client.post(CREATE, self._slot_data())['Location'], '/error/denied/')
        self.assertEqual(ScheduleSlot.objects.count(), 0)

    def test_end_must_be_after_start(self):
        self.client.force_login(self.doctor1)
        response = self.client.post(CREATE, self._slot_data(start_time='10:00', end_time='09:00'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(ScheduleSlot.objects.count(), 0)

    def test_past_slot_rejected(self):
        self.client.force_login(self.doctor1)
        past = (date.today() - timedelta(days=3)).strftime('%Y-%m-%d')
        response = self.client.post(CREATE, self._slot_data(date=past))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(ScheduleSlot.objects.count(), 0)

    def test_overlapping_slot_rejected_but_back_to_back_allowed(self):
        self._make_slot(self.doctor1, time(9, 0), time(9, 30))
        self.client.force_login(self.doctor1)
        response = self.client.post(CREATE, self._slot_data(start_time='09:15', end_time='09:45'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(ScheduleSlot.objects.count(), 1)
        response = self.client.post(CREATE, self._slot_data(start_time='09:30', end_time='10:00'))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(ScheduleSlot.objects.count(), 2)

    def test_same_time_for_different_doctors_allowed(self):
        self._make_slot(self.doctor2)
        self.client.force_login(self.doctor1)
        self.assertEqual(self.client.post(CREATE, self._slot_data()).status_code, 302)
        self.assertEqual(ScheduleSlot.objects.count(), 2)

    def test_doctor_only_manages_own_slots_and_admin_sees_all(self):
        self._make_slot(self.doctor1, time(9, 0), time(9, 30))
        self._make_slot(self.doctor2, time(10, 0), time(10, 30))
        self.client.force_login(self.doctor1)
        self.assertEqual(len(self.client.get(CREATE).context['managed_slots']), 1)
        self.client.force_login(self.admin)
        self.assertEqual(len(self.client.get(CREATE).context['managed_slots']), 2)

    def test_schedule_section_only_for_doctor_and_admin(self):
        for user, expected in ((self.doctor1, True), (self.admin, True), (self.patient, False)):
            self.client.force_login(user)
            response = self.client.get(CREATE)
            if expected:
                self.assertContains(response, 'Manage Schedule')
                self.assertContains(response, 'name="newslot-date"')
            else:
                self.assertNotContains(response, 'Manage Schedule')
                self.assertNotContains(response, 'newslot-date')


class TestScheduleDelete(ScheduleTestCase):
    def test_doctor_deletes_own_free_slot(self):
        slot = self._make_slot(self.doctor1)
        self.client.force_login(self.doctor1)
        response = self.client.post('/schedule/delete/', {'pk': slot.pk})
        self.assertEqual(response['Location'], CREATE)
        self.assertFalse(ScheduleSlot.objects.filter(pk=slot.pk).exists())

    def test_doctor_cannot_delete_another_doctors_slot(self):
        slot = self._make_slot(self.doctor2)
        self.client.force_login(self.doctor1)
        self.client.post('/schedule/delete/', {'pk': slot.pk})
        self.assertTrue(ScheduleSlot.objects.filter(pk=slot.pk).exists())

    def test_admin_deletes_any_slot(self):
        slot = self._make_slot(self.doctor2)
        self.client.force_login(self.admin)
        self.client.post('/schedule/delete/', {'pk': slot.pk})
        self.assertFalse(ScheduleSlot.objects.filter(pk=slot.pk).exists())

    def test_slot_with_active_appointment_cannot_be_deleted(self):
        slot = self._make_slot(self.doctor1, booked=True)
        self._make_appointment(slot)
        self.client.force_login(self.admin)
        self.client.post('/schedule/delete/', {'pk': slot.pk})
        self.assertTrue(ScheduleSlot.objects.filter(pk=slot.pk).exists())
        self.assertEqual(Appointment.objects.filter(slot=slot).count(), 1)

    def test_stale_booked_slot_without_appointment_can_be_deleted(self):
        # e.g. a slot created in Django admin and marked booked, with no appointment behind it
        slot = self._make_slot(self.doctor1, booked=True)
        self.client.force_login(self.doctor1)
        self.client.post('/schedule/delete/', {'pk': slot.pk})
        self.assertFalse(ScheduleSlot.objects.filter(pk=slot.pk).exists())

    def test_deleting_slot_keeps_cancelled_appointment(self):
        slot = self._make_slot(self.doctor1)
        appointment = self._make_appointment(slot, status="Cancelled")
        self.client.force_login(self.doctor1)
        self.client.post('/schedule/delete/', {'pk': slot.pk})
        self.assertFalse(ScheduleSlot.objects.filter(pk=slot.pk).exists())
        appointment.refresh_from_db()
        self.assertIsNone(appointment.slot)

    def test_get_and_bad_pk_do_not_delete(self):
        slot = self._make_slot(self.doctor1)
        self.client.force_login(self.doctor1)
        self.client.get('/schedule/delete/', {'pk': slot.pk})
        self.assertEqual(self.client.post('/schedule/delete/', {'pk': 'abc'})['Location'], CREATE)
        self.assertEqual(self.client.post('/schedule/delete/', {'pk': 999999})['Location'], CREATE)
        self.assertTrue(ScheduleSlot.objects.filter(pk=slot.pk).exists())

    def test_anonymous_cannot_delete(self):
        slot = self._make_slot(self.doctor1)
        self.assertEqual(self.client.post('/schedule/delete/', {'pk': slot.pk})['Location'], '/')
        self.assertTrue(ScheduleSlot.objects.filter(pk=slot.pk).exists())

    def test_patient_cannot_delete(self):
        slot = self._make_slot(self.doctor1)
        self.client.force_login(self.patient)
        response = self.client.post('/schedule/delete/', {'pk': slot.pk})
        self.assertEqual(response['Location'], '/error/denied/')
        self.assertTrue(ScheduleSlot.objects.filter(pk=slot.pk).exists())


class TestStaffCreateAppointment(ScheduleTestCase):
    """/appointment/create/ must let admin and doctor pick the patient."""

    def setUp(self):
        super(TestStaffCreateAppointment, self).setUp()
        self.slot = self._make_slot(self.doctor1)

    def _data(self, **overrides):
        data = {
            'description': 'Checkup',
            'symptom': self.symptom.pk,
            'hospital': self.hospital.pk,
            'doctor': self.doctor1.account.pk,
            'appointment_type': 'Offline',
            'slot': self.slot.pk,
        }
        data.update(overrides)
        return data

    def test_admin_page_has_patient_field(self):
        self.client.force_login(self.admin)
        response = self.client.get('/appointment/create/')
        self.assertContains(response, 'name="patient"')

    def test_patient_page_has_no_patient_field(self):
        self.client.force_login(self.patient)
        response = self.client.get('/appointment/create/')
        self.assertNotContains(response, 'name="patient"')

    def test_admin_books_for_a_patient(self):
        self.client.force_login(self.admin)
        response = self.client.post('/appointment/create/', self._data(patient=self.patient.account.pk))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], '/appointment/list/')
        appointment = Appointment.objects.get(slot=self.slot)
        self.assertEqual(appointment.patient, self.patient.account)
        self.assertEqual(appointment.doctor, self.doctor1.account)
        self.slot.refresh_from_db()
        self.assertTrue(self.slot.is_booked)

    def test_doctor_books_for_a_patient(self):
        self.client.force_login(self.doctor1)
        response = self.client.post('/appointment/create/', self._data(patient=self.patient.account.pk))
        self.assertEqual(response['Location'], '/appointment/list/')
        self.assertEqual(Appointment.objects.get(slot=self.slot).patient, self.patient.account)

    def test_staff_booking_requires_a_patient(self):
        self.client.force_login(self.admin)
        response = self.client.post('/appointment/create/', self._data())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Appointment.objects.count(), 0)
        self.slot.refresh_from_db()
        self.assertFalse(self.slot.is_booked)

    def test_patient_still_books_for_themselves(self):
        self.client.force_login(self.patient)
        response = self.client.post('/appointment/create/', self._data())
        self.assertEqual(response['Location'], '/profile/')
        self.assertEqual(Appointment.objects.get(slot=self.slot).patient, self.patient.account)

    def test_lab_user_is_denied(self):
        self.client.force_login(self.lab)
        self.assertEqual(self.client.get('/appointment/create/')['Location'], '/error/denied/')
        self.client.post('/appointment/create/', self._data())
        self.assertEqual(Appointment.objects.count(), 0)

    def test_walkin_page_accepts_a_patient(self):
        self.client.force_login(self.admin)
        response = self.client.post('/appointment/walkin/', self._data(patient=self.patient.account.pk))
        self.assertEqual(response['Location'], '/appointment/list/')
        self.assertEqual(Appointment.objects.get(slot=self.slot).patient, self.patient.account)