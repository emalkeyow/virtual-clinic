import unittest
from django.test import TestCase
from django.urls import resolve
from server.views_appointment import *
import colorama
from colorama import Fore, Style

class TestAppointmentViews(TestCase):

	def test_appointment_list(self):
		from server.views_appointment import list_view
		print(Fore.YELLOW + "Testing appointment list")
		print(Style.RESET_ALL)
		found = resolve('/appointment/list/')
		result=self.assertEqual(found.func, list_view)
		if result == None:
			print(Fore.GREEN + "appointment list verified")
			print(Style.RESET_ALL)

	def test_appointment_calendar(self):
		from server.views_appointment import calendar_view
		print(Fore.YELLOW + "Testing appointment calender")
		print(Style.RESET_ALL)
		found = resolve('/appointment/calendar/')
		result=self.assertEqual(found.func, calendar_view)
		if result == None:
			print(Fore.GREEN + "appointment calender verified")
			print(Style.RESET_ALL)

	def test_appointment_update(self):
		from server.views_appointment import update_view
		print(Fore.YELLOW + "Testing appointment update")
		print(Style.RESET_ALL)
		found = resolve('/appointment/update/')
		result=self.assertEqual(found.func, update_view)
		if result == None:
			print(Fore.GREEN + "appointment update verified")
			print(Style.RESET_ALL)

	def test_appointment_create(self):
		from server.views_home import appointment_create_view as create_view
		print(Fore.YELLOW + "Testing appointment create")
		print(Style.RESET_ALL)
		found = resolve('/appointment/create/')
		result=self.assertEqual(found.func, create_view)
		if result == None:
			print(Fore.GREEN + "appointment create verified")
			print(Style.RESET_ALL)

class TestAppointmentUpdate(TestCase):
    """Regression tests for /appointment/update/."""

    def setUp(self):
        from datetime import timedelta
        from django.test import Client
        from django.utils import timezone
        from server import views
        from server.models import Account, Appointment, Hospital, Location, Symptom

        self.client = Client()
        loc1 = Location.objects.create(city='City', zip='1', state='State', address='Addr 1')
        loc2 = Location.objects.create(city='City', zip='2', state='State', address='Addr 2')
        self.hospital1 = Hospital.objects.create(name='Hospital One', phone='1234567890', location=loc1)
        self.hospital2 = Hospital.objects.create(name='Hospital Two', phone='1234567891', location=loc2)
        self.symptom = Symptom.objects.create(name='Cough', description='Dry cough')

        self.patient_user = views.register_user('patient@test.com', 'pw-12345-pw', 'Pat', 'Ient', Account.ACCOUNT_PATIENT)
        self.doctor_user = views.register_user('doctor@test.com', 'pw-12345-pw', 'Doc', 'Tor', Account.ACCOUNT_DOCTOR)

        self.start = timezone.now() + timedelta(days=1)
        self.end = self.start + timedelta(minutes=30)
        self.appointment = Appointment.objects.create(
            doctor=self.doctor_user.account,
            patient=self.patient_user.account,
            description='Original description',
            symptom=None,
            hospital=self.hospital1,
            appointment_type='Offline',
            startTime=self.start,
            endTime=self.end,
        )
        self.url = '/appointment/update/?pk=%d' % self.appointment.pk

    def _post_data(self, **overrides):
        data = {
            'description': 'Changed description',
            'symptom': self.symptom.pk,
            'hospital': self.hospital2.pk,
            'appointment_type': 'Online',
        }
        data.update(overrides)
        return data

    def test_patient_can_open_update_page(self):
        self.client.force_login(self.patient_user)
        self.assertEqual(self.client.get(self.url).status_code, 200)

    def test_doctor_can_open_update_page(self):
        self.client.force_login(self.doctor_user)
        self.assertEqual(self.client.get(self.url).status_code, 200)

    def test_patient_can_update_fields_and_doctor_is_notified(self):
        from server.models import Appointment, Notification
        self.client.force_login(self.patient_user)
        response = self.client.post(self.url, self._post_data())
        self.assertEqual(response.status_code, 200)
        appointment = Appointment.objects.get(pk=self.appointment.pk)
        self.assertEqual(appointment.description, 'Changed description')
        self.assertEqual(appointment.symptom, self.symptom)
        self.assertEqual(appointment.hospital, self.hospital2)
        self.assertEqual(appointment.appointment_type, 'Online')
        self.assertEqual(appointment.patient, self.patient_user.account)
        self.assertEqual(appointment.doctor, self.doctor_user.account)
        self.assertEqual(appointment.startTime, self.start)
        self.assertEqual(appointment.endTime, self.end)
        self.assertEqual(Notification.objects.filter(account=self.doctor_user.account).count(), 1)

    def test_doctor_can_update_fields_and_patient_is_notified(self):
        from server.models import Notification
        self.client.force_login(self.doctor_user)
        response = self.client.post(self.url, self._post_data())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Notification.objects.filter(account=self.patient_user.account).count(), 1)

    def test_invalid_post_does_not_save(self):
        from server.models import Appointment
        self.client.force_login(self.patient_user)
        response = self.client.post(self.url, self._post_data(description=''))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Appointment.objects.get(pk=self.appointment.pk).description, 'Original description')

    def test_cancelled_appointment_cannot_be_modified(self):
        from server.models import Appointment
        self.appointment.status = 'Cancelled'
        self.appointment.save()
        self.client.force_login(self.patient_user)
        self.client.post(self.url, self._post_data())
        self.assertEqual(Appointment.objects.get(pk=self.appointment.pk).description, 'Original description')
