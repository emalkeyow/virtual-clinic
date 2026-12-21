from django.test import TestCase

from server import views
from server.models import Account, Notification


class TestStandaloneScope(TestCase):
    """The system is appointment scheduling only: no pharmacy, lab or messaging."""

    def setUp(self):
        self.patient = views.register_user('p@test.com', 'pw-12345-pw', 'Pat', 'Ient', Account.ACCOUNT_PATIENT)
        self.admin = views.register_user('a@test.com', 'pw-12345-pw', 'Ad', 'Min', Account.ACCOUNT_ADMIN)

    def test_removed_routes_are_gone(self):
        self.client.force_login(self.admin)
        for url in ['/message/list/', '/message/new/', '/medtest/list/', '/medtest/upload/',
                    '/prescription/list/', '/prescription/create/', '/pdf/']:
            self.assertEqual(self.client.get(url).status_code, 404, url)

    def test_staff_roles_are_doctor_and_admin_only(self):
        roles = [value for value, _ in Account.EMPLOYEE_TYPES]
        self.assertEqual(roles, [Account.ACCOUNT_DOCTOR, Account.ACCOUNT_ADMIN])

    def test_admin_cannot_assign_lab_or_chemist_role(self):
        self.client.force_login(self.admin)
        for role in (Account.ACCOUNT_LAB, Account.ACCOUNT_CHEMIST):
            self.client.post('/admin/users/', {'pk': self.patient.account.pk, 'role': role})
            self.patient.account.refresh_from_db()
            self.assertEqual(self.patient.account.role, Account.ACCOUNT_PATIENT)

    def test_sidebar_has_no_messages_link(self):
        self.client.force_login(self.patient)
        self.assertNotContains(self.client.get('/profile/'), '/message/list/')

    def test_profile_shows_notifications_and_marks_them_read(self):
        Notification.objects.create(account=self.patient.account, message='Appointment created: test')
        response = self.client.force_login(self.patient) or self.client.get('/profile/')
        self.assertContains(response, 'Appointment created: test')
        self.assertFalse(Notification.objects.filter(account=self.patient.account, read=False).exists())

    def test_sidebar_badge_counts_unread_notifications(self):
        Notification.objects.create(account=self.patient.account, message='one')
        Notification.objects.create(account=self.patient.account, message='two')
        self.client.force_login(self.patient)
        # any page other than the profile page (which marks them read)
        response = self.client.get('/appointment/list/')
        self.assertEqual(response.context['unread_notification_count'], 2)
        self.assertContains(response, '<span class="badge" style="background-color:#F09217;">2</span>')
        self.client.get('/profile/')
        response = self.client.get('/appointment/list/')
        self.assertEqual(response.context['unread_notification_count'], 0)
        self.assertNotContains(response, 'class="badge"')
