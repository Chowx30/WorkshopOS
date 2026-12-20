from datetime import timedelta
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from customers.linking import REDEMPTION_LIMIT, UNAVAILABLE_MESSAGE, code_digest, issue_link_code
from customers.models import AccountLinkQuota, WorkshopCustomer, WorkshopCustomerLinkCode
from job_cards.models import JobCard
from vehicles.models import PersonalVehicle, PersonalVehicleAssociation, Vehicle
from workshops.models import Workshop

from .models import User


class CustomerIntegrationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.customer = User.objects.create_user(username='car-owner', password='Fictional-Customer-Password')
        cls.other = User.objects.create_user(username='other-owner')
        cls.owner = User.objects.create_user(username='workshop-owner', role=User.Role.WORKSHOP_ADMIN)
        cls.other_owner = User.objects.create_user(username='second-workshop-owner', role=User.Role.WORKSHOP_ADMIN)
        cls.workshop = Workshop.objects.create(owner=cls.owner, name='Example Motor Works', city='Dhaka', description='PRIVATE-SHOP-DESCRIPTION')
        cls.other_workshop = Workshop.objects.create(owner=cls.other_owner, name='Example Garage')
        cls.record = WorkshopCustomer.objects.create(
            workshop=cls.workshop, full_name='Private Walk-In', phone='01700000000', notes='PRIVATE-CUSTOMER-NOTES',
        )
        cls.other_record = WorkshopCustomer.objects.create(
            workshop=cls.other_workshop, account=cls.other, full_name='Second Walk-In', phone='01700000001',
        )
        cls.vehicle = Vehicle.objects.create(workshop=cls.workshop, customer=cls.record, make='Ford', model='Focus', registration_number='SHOP-01')
        cls.other_vehicle = Vehicle.objects.create(workshop=cls.other_workshop, customer=cls.other_record, make='OTHER-MAKE', model='Other', registration_number='SHOP-02')
        cls.job = JobCard.objects.create(
            workshop=cls.workshop, customer=cls.record, vehicle=cls.vehicle, complaint='Fictional brake noise',
            diagnosis='PRIVATE-DIAGNOSIS', notes='PRIVATE-JOB-NOTES',
        )

    def setUp(self):
        self.client.force_login(self.customer)
        self.workshop_client = Client()
        self.workshop_client.force_login(self.owner)
        self.profile = reverse('customer_portal:profile')
        self.dashboard = reverse('customer_portal:dashboard')
        self.garage = reverse('customer_portal:garage')
        self.add = reverse('customer_portal:garage_add')
        self.link = reverse('customer_portal:link')
        self.confirm = reverse('customer_portal:confirm_link')
        self.issue = reverse('customers:issue_link_code', args=[self.record.pk])
        self.revoke = reverse('customers:revoke_link_code', args=[self.record.pk])
        self.form_data = {'registration_number': 'PERSONAL-01', 'make': 'Ford', 'model': 'Focus', 'year': 2021, 'color': 'Blue'}

    def personal_vehicle(self, owner=None, **attributes):
        return PersonalVehicle.objects.create(owner=owner or self.customer, **{**self.form_data, **attributes})

    def route_for(self, page, vehicle):
        return reverse(f'customer_portal:garage_{page}', args=[vehicle.pk])

    def get_code(self):
        response = self.workshop_client.post(self.issue)
        self.assertEqual(response.status_code, 200)
        return response.context['code']

    def preview(self, code, client=None):
        client = client or self.client
        self.assertRedirects(client.post(self.link, {'code': code}), self.confirm, fetch_redirect_response=False)
        response = client.get(self.confirm)
        self.assertEqual(response.status_code, 200)
        return response.context['form'].initial['confirmation']

    def attach_customer(self):
        self.record.account = self.customer
        self.record.save(update_fields=['account'])

    def test_profile_exposes_and_updates_only_permitted_fields(self):
        response = self.client.get(self.profile, {'user': self.other.pk})
        self.assertEqual(set(response.context['form'].fields), {'first_name', 'last_name', 'email', 'username'})
        self.assertNotContains(response, self.customer.password)
        self.assertNotContains(response, self.other.username)
        fields = {'first_name': 'Avery', 'last_name': 'Example', 'email': 'new@example.com', 'username': 'new-car-owner'}
        self.assertRedirects(self.client.post(self.profile, fields), self.profile)
        self.customer.refresh_from_db()
        self.assertEqual({field: getattr(self.customer, field) for field in fields}, fields)
        self.assertTrue(self.customer.check_password('Fictional-Customer-Password'))
        self.assertContains(self.client.get(self.dashboard), 'Welcome back, Avery')

    def test_profile_rejects_privilege_forgery_and_duplicate_username(self):
        response = self.client.post(self.profile, {'username': self.customer.username, 'role': User.Role.WORKSHOP_ADMIN, 'password': 'forged', 'is_staff': '1'})
        self.assertTrue(response.context['form'].non_field_errors())
        for username in (self.other.username, self.other.username.upper()):
            response = self.client.post(self.profile, {'username': username})
            self.assertIn('username', response.context['form'].errors)
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.username, 'car-owner')
        self.assertEqual(self.customer.role, User.Role.CUSTOMER)
        self.assertFalse(self.customer.is_staff)

    def test_profile_handles_database_username_conflict(self):
        from sqlite3 import IntegrityError as SQLiteIntegrityError

        conflict = IntegrityError('duplicate username')
        conflict.__cause__ = SQLiteIntegrityError('UNIQUE constraint failed: accounts_user.username')
        with patch.object(User, 'save', side_effect=conflict):
            response = self.client.post(self.profile, {'username': 'available-during-validation'})
        self.assertIn('username', response.context['form'].errors)

    def test_personal_garage_is_independent_and_supports_add_edit_and_pagination(self):
        self.assertContains(self.client.get(self.garage), 'No personal vehicles yet')
        self.assertFalse(self.customer.workshop_customer_records.exists())
        response = self.client.post(self.add, self.form_data)
        vehicle = self.customer.personal_vehicles.get()
        self.assertRedirects(response, self.route_for('detail', vehicle))
        self.assertContains(self.client.get(response.url), 'PERSONAL-01')
        self.assertRedirects(self.client.post(self.route_for('edit', vehicle), {**self.form_data, 'color': 'Green', 'year': ''}), self.route_for('detail', vehicle))
        vehicle.refresh_from_db()
        self.assertEqual(vehicle.color, 'Green')
        self.assertIsNone(vehicle.year)
        self.assertGreaterEqual(vehicle.updated_at, vehicle.created_at)
        detail = self.client.get(self.route_for('detail', vehicle))
        self.assertContains(detail, f'datetime="{vehicle.created_at.isoformat()}"')
        self.assertContains(detail, f'datetime="{vehicle.updated_at.isoformat()}"')
        for index in range(12):
            self.personal_vehicle(registration_number=f'SECOND-{index:02}')
        self.personal_vehicle(owner=self.other, registration_number='PRIVATE-PERSONAL')
        response = self.client.get(self.garage, {'page': 2})
        self.assertEqual(response.context['paginator'].count, 13)
        self.assertContains(response, 'SECOND-11')
        self.assertNotContains(response, 'PRIVATE-PERSONAL')
        self.assertContains(self.client.get(self.dashboard), 'PERSONAL-01')

    def test_garage_rejects_foreign_ids_forged_ownership_and_invalid_vehicle_data(self):
        owned = self.personal_vehicle()
        foreign = self.personal_vehicle(owner=self.other)
        for action in ('detail', 'edit', 'associate'):
            with self.subTest(action=action):
                url = self.route_for(action, foreign)
                self.assertEqual(self.client.get(url).status_code, 404)
                if action != 'detail':
                    self.assertEqual(self.client.post(url, self.form_data).status_code, 404)
        for url in (self.add, self.route_for('edit', owned)):
            self.assertTrue(self.client.post(url, {**self.form_data, 'owner': self.other.pk}).context['form'].non_field_errors())
            self.assertIn('year', self.client.post(url, {**self.form_data, 'year': 10000}).context['form'].errors)
        self.assertEqual(PersonalVehicle.objects.count(), 2)
        self.assertEqual(self.client.get(self.route_for('detail', owned) + 'delete/').status_code, 404)

    def test_personal_vehicle_model_enforces_role_immutable_owner_and_database_year(self):
        with self.assertRaises(ValidationError):
            self.personal_vehicle(owner=self.owner)
        vehicle = self.personal_vehicle()
        vehicle.owner = self.other
        with self.assertRaises(ValidationError):
            vehicle.save(update_fields=['owner'])
        with self.assertRaises(ValidationError):
            self.customer.role = User.Role.WORKSHOP_ADMIN
            self.customer.save(update_fields=['role'])
        with self.assertRaises(IntegrityError), transaction.atomic():
            PersonalVehicle.objects.filter(pk=vehicle.pk).update(year=0)

    def test_customer_and_workshop_roles_scope_all_new_endpoints(self):
        vehicle = self.personal_vehicle()
        urls = (self.profile, self.garage, self.add, self.link, self.confirm, *(self.route_for(name, vehicle) for name in ('detail', 'edit', 'associate')))
        anonymous = Client()
        for url in urls:
            self.assertEqual(self.workshop_client.get(url).status_code, 403)
            self.assertTrue(anonymous.get(url).url.startswith(reverse('accounts:login')))
        for url in (self.issue, self.revoke):
            self.assertEqual(self.client.post(url).status_code, 403)
            self.assertEqual(self.workshop_client.get(url).status_code, 405)
        for name in ('issue_link_code', 'revoke_link_code'):
            self.assertEqual(self.workshop_client.post(reverse(f'customers:{name}', args=[self.other_record.pk])).status_code, 404)
        self.assertEqual(self.workshop_client.post(self.issue, {'workshop_id': self.other_workshop.pk}).status_code, 400)
        self.assertFalse(WorkshopCustomerLinkCode.objects.exists())

    def test_all_new_writes_require_csrf(self):
        authenticated = Client(enforce_csrf_checks=True)
        vehicle = self.personal_vehicle()
        authenticated.force_login(self.customer)
        for url in (self.profile, self.add, self.link, self.confirm, self.route_for('edit', vehicle), self.route_for('associate', vehicle)):
            self.assertEqual(authenticated.post(url).status_code, 403)
        authenticated.force_login(self.owner)
        for url in (self.issue, self.revoke):
            self.assertEqual(authenticated.post(url).status_code, 403)
        self.assertFalse(WorkshopCustomerLinkCode.objects.exists())

    def test_code_storage_preview_and_confirmation_reveal_only_authorized_data(self):
        response = self.workshop_client.post(self.issue)
        self.assertIn('no-store', response['Cache-Control'])
        code = response.context['code']
        self.assertRegex(code, r'^[A-Za-z0-9_-]{32}$')
        issued = WorkshopCustomerLinkCode.objects.get(customer=self.record)
        self.assertEqual(issued.digest, code_digest(code))
        self.assertNotEqual(issued.digest, code)
        self.assertEqual(issued.expires_at - issued.issued_at, timedelta(minutes=15))
        self.assertNotContains(self.workshop_client.get(reverse('customers:detail', args=[self.record.pk])), code)
        self.assertNotContains(self.client.get(self.dashboard), self.job.reference)

        nonce = self.preview(code)
        preview = self.client.get(self.confirm)
        self.assertContains(preview, self.workshop.name)
        self.assertContains(preview, self.workshop.city)
        self.assertIn('no-store', preview['Cache-Control'])
        for text in (code, issued.digest, self.record.full_name, self.record.phone, self.record.notes, self.workshop.description, self.customer.email or 'PRIVATE-ACCOUNT-EMAIL'):
            self.assertNotContains(preview, text)
        self.assertNotIn(code, repr(self.client.session.items()))
        self.record.refresh_from_db()
        self.assertIsNone(self.record.account_id)

        self.assertRedirects(self.client.post(self.confirm, {'confirmation': nonce}), self.dashboard)
        issued.refresh_from_db()
        self.record.refresh_from_db()
        self.assertIsNotNone(issued.consumed_at)
        self.assertEqual(self.record.account, self.customer)
        dashboard = self.client.get(self.dashboard)
        self.assertContains(dashboard, self.job.reference)
        self.assertContains(dashboard, self.workshop.name)
        for text in (self.job.notes, self.job.diagnosis, self.record.notes, self.other_vehicle.registration_number):
            self.assertNotContains(dashboard, text)

    def test_replacement_revocation_and_expiry_invalidate_codes_and_pending_reviews(self):
        code = self.get_code()
        nonce = self.preview(code)
        replacement = self.get_code()
        self.assertNotEqual(code, replacement)
        self.assertRedirects(self.client.post(self.confirm, {'confirmation': nonce}), self.link, fetch_redirect_response=False)
        nonce = self.preview(replacement)
        self.assertEqual(self.workshop_client.post(self.revoke).status_code, 302)
        self.assertIsNotNone(WorkshopCustomerLinkCode.objects.get(customer=self.record).revoked_at)
        self.assertRedirects(self.client.post(self.confirm, {'confirmation': nonce}), self.link, fetch_redirect_response=False)
        expiring = self.get_code()
        self.preview(expiring)
        now = timezone.now()
        WorkshopCustomerLinkCode.objects.filter(customer=self.record).update(issued_at=now - timedelta(minutes=16), expires_at=now - timedelta(minutes=1))
        self.assertRedirects(self.client.get(self.confirm), self.link, fetch_redirect_response=False)
        self.assertRedirects(self.client.post(self.link, {'code': expiring}), self.link, fetch_redirect_response=False)
        self.record.refresh_from_db()
        self.assertIsNone(self.record.account)

    def test_confirm_is_session_bound_and_rejects_forged_fields_and_replay(self):
        code = self.get_code()
        nonce = self.preview(code)
        second_session = Client()
        second_session.force_login(self.customer)
        self.assertRedirects(second_session.post(self.confirm, {'confirmation': nonce}), self.link, fetch_redirect_response=False)
        self.assertRedirects(self.client.post(self.confirm, {'confirmation': nonce, 'account': self.other.pk}), self.link, fetch_redirect_response=False)
        self.assertRedirects(self.client.post(self.confirm, {'confirmation': nonce}), self.dashboard, fetch_redirect_response=False)
        self.assertRedirects(self.client.post(self.confirm, {'confirmation': nonce}), self.link, fetch_redirect_response=False)
        second_session.force_login(self.other)
        self.assertRedirects(second_session.post(self.link, {'code': code}), self.link, fetch_redirect_response=False)
        self.record.refresh_from_db()
        self.assertEqual(self.record.account, self.customer)

    def test_rate_limit_counts_invalid_attempts_across_sessions_and_resets_after_window(self):
        second_session = Client()
        second_session.force_login(self.customer)
        start = timezone.now().replace(minute=0, second=0, microsecond=0)
        with patch('customers.linking.timezone.now', return_value=start):
            for _ in range(REDEMPTION_LIMIT):
                self.assertEqual(self.client.post(self.link, {'code': 'invalid'}).status_code, 302)
            response = second_session.post(self.link, {'code': self.get_code()})
        self.assertEqual(response.status_code, 429)
        self.assertGreater(int(response['Retry-After']), 0)
        self.assertEqual(AccountLinkQuota.objects.get(account=self.customer).attempts, REDEMPTION_LIMIT)
        with patch('customers.linking.timezone.now', return_value=start + timedelta(minutes=16)):
            self.assertEqual(second_session.post(self.link, {'code': 'invalid'}).status_code, 302)
            self.assertEqual(AccountLinkQuota.objects.get(account=self.customer).attempts, 1)

    def test_issuance_is_rate_limited_but_owner_can_still_revoke(self):
        with patch('customers.views.ISSUANCE_LIMIT', 1):
            self.get_code()
            issued = WorkshopCustomerLinkCode.objects.get(customer=self.record)
            response = self.workshop_client.post(self.issue)
        self.assertEqual(response.status_code, 429)
        self.assertIn('Retry-After', response)
        self.assertEqual(WorkshopCustomerLinkCode.objects.get(customer=self.record).digest, issued.digest)
        self.assertEqual(self.workshop_client.post(self.revoke).status_code, 302)
        issued.refresh_from_db()
        self.assertIsNotNone(issued.revoked_at)

    def test_forged_and_unknown_codes_return_same_public_error(self):
        code = self.get_code()
        for submitted in ({'code': 'A' * 32}, {'code': code, 'customer_id': self.other_record.pk}):
            self.assertContains(self.client.post(self.link, submitted, follow=True), UNAVAILABLE_MESSAGE)
        self.record.refresh_from_db()
        self.assertIsNone(self.record.account_id)

    def test_link_for_moved_customer_cannot_be_redeemed(self):
        nonce = self.preview(self.get_code())
        # Simulate an external reassignment that bypasses the normal model rules.
        WorkshopCustomer.objects.filter(pk=self.record.pk).update(workshop=self.other_workshop)
        self.assertRedirects(self.client.post(self.confirm, {'confirmation': nonce}), self.link, fetch_redirect_response=False)
        self.record.refresh_from_db()
        self.assertIsNone(self.record.account_id)

    def test_linking_preserves_existing_accounts_and_allows_multiple_workshops(self):
        code = self.get_code()
        self.record.account = self.other
        self.record.save(update_fields=['account'])
        self.assertContains(self.client.post(self.link, {'code': code}, follow=True), UNAVAILABLE_MESSAGE)
        self.assertEqual(self.workshop_client.post(self.issue).status_code, 302)
        self.record.refresh_from_db()
        self.assertEqual(self.record.account, self.other)
        for owner, workshop in ((self.owner, self.workshop), (self.other_owner, self.other_workshop)):
            record = WorkshopCustomer.objects.create(workshop=workshop, full_name='Multi Workshop Owner', phone=self.record.phone)
            code, _ = issue_link_code(owner, record.pk)
            nonce = self.preview(code)
            self.assertRedirects(self.client.post(self.confirm, {'confirmation': nonce}), self.dashboard, fetch_redirect_response=False)
        self.assertEqual(self.client.get(self.dashboard).context['summary']['workshops'], 2)
        self.assertEqual(self.customer.workshop_customer_records.count(), 2)

    def test_workshop_form_does_not_overwrite_a_concurrent_account_link(self):
        from customers.forms import WorkshopCustomerUpdateForm

        form = WorkshopCustomerUpdateForm({'full_name': 'Updated', 'phone': self.record.phone}, instance=self.record)
        self.assertTrue(form.is_valid())
        WorkshopCustomer.objects.filter(pk=self.record.pk).update(account=self.customer)
        form.save()
        self.record.refresh_from_db()
        self.assertEqual(self.record.account, self.customer)
        self.assertEqual(self.record.full_name, 'Updated')

    def test_association_is_explicit_and_jobs_and_workshop_vehicle_stay_intact(self):
        self.attach_customer()
        personal = self.personal_vehicle(registration_number=self.vehicle.registration_number)
        url = self.route_for('associate', personal)
        self.assertFalse(PersonalVehicleAssociation.objects.exists())
        self.assertContains(self.client.get(url), self.vehicle.registration_number)
        self.assertNotContains(self.client.get(url), self.other_vehicle.registration_number)
        before = (Vehicle.objects.get(pk=self.vehicle.pk).__dict__, JobCard.objects.get(pk=self.job.pk).__dict__)
        self.assertRedirects(self.client.post(url, {'workshop_vehicle': self.vehicle.pk}), self.route_for('detail', personal))
        association = PersonalVehicleAssociation.objects.get()
        self.assertEqual((association.personal_vehicle, association.workshop_vehicle, association.workshop), (personal, self.vehicle, self.workshop))
        self.assertContains(self.client.get(self.route_for('detail', personal)), self.workshop.name)
        for snapshot, refreshed in zip(before, (Vehicle.objects.get(pk=self.vehicle.pk), JobCard.objects.get(pk=self.job.pk))):
            self.assertEqual({k: v for k, v in refreshed.__dict__.items() if k != '_state'}, {k: v for k, v in snapshot.items() if k != '_state'})

    def test_forged_associations_and_inconsistent_workshop_relationships_are_rejected(self):
        self.attach_customer()
        personal = self.personal_vehicle()
        url = self.route_for('associate', personal)
        forged = {'workshop_vehicle': self.vehicle.pk, 'workshop_id': self.other_workshop.pk}
        self.assertTrue(self.client.post(url, forged).context['form'].non_field_errors())
        self.assertIn('workshop_vehicle', self.client.post(url, {'workshop_vehicle': self.other_vehicle.pk}).context['form'].errors)
        Vehicle.objects.filter(pk=self.vehicle.pk).update(workshop=self.other_workshop)
        self.assertIn('workshop_vehicle', self.client.post(url, {'workshop_vehicle': self.vehicle.pk}).context['form'].errors)
        with self.assertRaises(ValidationError):
            PersonalVehicleAssociation.objects.create(personal_vehicle=personal, workshop_vehicle=self.vehicle, workshop=self.workshop)
        self.assertFalse(PersonalVehicleAssociation.objects.exists())

    def test_association_model_uniqueness_and_stale_link_visibility(self):
        self.attach_customer()
        personal = self.personal_vehicle()
        PersonalVehicleAssociation.objects.create(personal_vehicle=personal, workshop_vehicle=self.vehicle, workshop=self.workshop)
        second = Vehicle.objects.create(customer=self.record, workshop=self.workshop, registration_number='SECOND', make='Ford', model='Fiesta')
        with self.assertRaises(IntegrityError), transaction.atomic():
            PersonalVehicleAssociation.objects.create(personal_vehicle=personal, workshop_vehicle=second, workshop=self.workshop)
        with self.assertRaises(IntegrityError), transaction.atomic():
            PersonalVehicleAssociation.objects.create(personal_vehicle=self.personal_vehicle(), workshop_vehicle=self.vehicle, workshop=self.workshop)
        WorkshopCustomer.objects.filter(pk=self.record.pk).update(account=self.other)
        response = self.client.get(self.route_for('detail', personal))
        self.assertContains(response, 'No workshop vehicles associated')
        self.assertNotContains(response, self.vehicle.registration_number)

    def test_one_personal_vehicle_can_be_associated_at_multiple_linked_workshops(self):
        self.attach_customer()
        another_record = WorkshopCustomer.objects.create(
            workshop=self.other_workshop, account=self.customer, full_name='Linked walk-in', phone='01700000002',
        )
        another_vehicle = Vehicle.objects.create(
            workshop=self.other_workshop, customer=another_record, registration_number='ANOTHER-SHOP', make='Ford', model='Focus',
        )
        personal = self.personal_vehicle()
        for vehicle in (self.vehicle, another_vehicle):
            self.assertRedirects(
                self.client.post(self.route_for('associate', personal), {'workshop_vehicle': vehicle.pk}),
                self.route_for('detail', personal), fetch_redirect_response=False,
            )
        associations = PersonalVehicleAssociation.objects.filter(personal_vehicle=personal)
        self.assertCountEqual(associations.values_list('workshop_id', flat=True), [self.workshop.pk, self.other_workshop.pk])
