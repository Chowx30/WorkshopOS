from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.forms import modelform_factory
from django.test import TestCase

from .models import Workshop


# Use the configured user model without changing its authentication behavior.
User = get_user_model()


class WorkshopModelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(
            username='workshop-owner', role=User.Role.WORKSHOP_ADMIN,
        )
        cls.other_owner = User.objects.create_user(
            username='other-workshop-owner', role=User.Role.WORKSHOP_ADMIN,
        )

    def create_workshop(self, **overrides):
        # Validate explicitly because Django's save() does not call full_clean().
        workshop = Workshop(**{'name': 'Dhaka Auto Care', 'owner': self.owner, **overrides})
        workshop.full_clean()
        workshop.save()
        return workshop

    def test_minimal_workshop_has_active_default_and_optional_empty_details(self):
        workshop = self.create_workshop()
        workshop.refresh_from_db()

        self.assertTrue(workshop.is_active)
        self.assertEqual(workshop.owner, self.owner)
        for field in ('description', 'phone', 'email', 'address', 'area', 'city'):
            with self.subTest(field=field):
                self.assertEqual(getattr(workshop, field), '')
        self.assertIsNotNone(workshop.created_at)
        self.assertIsNotNone(workshop.updated_at)

    def test_contact_and_location_details_are_saved(self):
        details = {
            'description': 'Vehicle maintenance and repairs.',
            'phone': '+880 1712-345678',
            'email': 'service@example.com',
            'address': '12 Main Road\nGround floor',
            'area': 'Mirpur',
            'city': 'Dhaka',
        }
        workshop = self.create_workshop(**details)
        workshop.refresh_from_db()

        for field, value in details.items():
            with self.subTest(field=field):
                self.assertEqual(getattr(workshop, field), value)

    def test_second_workshop_for_the_same_owner_fails_model_validation(self):
        first = self.create_workshop()
        second = Workshop(name='Another workshop', owner=self.owner)

        with self.assertRaises(ValidationError) as error:
            second.full_clean()

        self.assertIn('owner', error.exception.message_dict)
        self.assertEqual(list(Workshop.objects.all()), [first])

    def test_database_rejects_a_second_workshop_even_without_model_validation(self):
        first = self.create_workshop()

        # The database also rejects duplicate ownership when full_clean() is skipped.
        with self.assertRaises(IntegrityError), transaction.atomic():
            Workshop.objects.create(name='Another workshop', owner=self.owner)

        self.assertEqual(list(Workshop.objects.all()), [first])

    def test_database_rejects_reassigning_a_workshop_to_an_existing_owner(self):
        first = self.create_workshop()
        second = self.create_workshop(owner=self.other_owner)

        with self.assertRaises(IntegrityError), transaction.atomic():
            Workshop.objects.filter(pk=second.pk).update(owner=self.owner)

        second.refresh_from_db()
        self.assertEqual(second.owner, self.other_owner)
        self.assertTrue(Workshop.objects.filter(pk=first.pk, owner=self.owner).exists())

    def test_workshop_admin_can_exist_without_a_workshop(self):
        self.assertEqual(Workshop.objects.filter(owner=self.owner).count(), 0)

        # A missing reverse relation is normal until this admin owns a workshop.
        with self.assertRaises(Workshop.DoesNotExist):
            self.owner.workshop

    def test_workshop_names_can_be_shared_by_different_owners(self):
        first = self.create_workshop()
        second = self.create_workshop(owner=self.other_owner)

        self.assertEqual(first.name, second.name)
        self.assertEqual(self.owner.workshop, first)
        self.assertEqual(self.other_owner.workshop, second)

    def test_deleting_an_owner_is_protected(self):
        workshop = self.create_workshop()

        with self.assertRaises(ProtectedError):
            self.owner.delete()

        self.assertTrue(User.objects.filter(pk=self.owner.pk).exists())
        self.assertTrue(Workshop.objects.filter(pk=workshop.pk, owner=self.owner).exists())

    def test_deleting_an_owner_through_a_queryset_is_also_protected(self):
        workshop = self.create_workshop()

        with self.assertRaises(ProtectedError):
            User.objects.filter(pk=self.owner.pk).delete()

        self.assertTrue(Workshop.objects.filter(pk=workshop.pk).exists())

    def test_owner_is_required_by_model_validation(self):
        workshop = Workshop(name='Ownerless workshop')

        with self.assertRaises(ValidationError) as error:
            workshop.full_clean()

        self.assertIn('owner', error.exception.message_dict)

    def test_database_rejects_a_workshop_without_an_owner(self):
        # Keep the expected database error inside its own transaction.
        with self.assertRaises(IntegrityError), transaction.atomic():
            Workshop.objects.create(name='Ownerless workshop')

    def test_unknown_owner_is_rejected_by_model_validation(self):
        workshop = Workshop(name='Unknown owner', owner_id=self.other_owner.pk + 1000)

        with self.assertRaises(ValidationError) as error:
            workshop.full_clean()

        self.assertIn('owner', error.exception.message_dict)

    def test_only_workshop_admins_pass_owner_validation(self):
        for role in User.Role:
            if role == User.Role.WORKSHOP_ADMIN:
                continue
            with self.subTest(role=role):
                user = User.objects.create_user(username=f'owner-{role}', role=role)
                workshop = Workshop(name='Invalid owner role', owner=user)

                with self.assertRaises(ValidationError) as error:
                    workshop.full_clean()

                self.assertIn('owner', error.exception.message_dict)
        self.assertEqual(Workshop.objects.count(), 0)

    def test_changing_owner_to_a_customer_fails_validation(self):
        workshop = self.create_workshop()
        customer = User.objects.create_user(username='customer-owner')
        workshop.owner = customer

        with self.assertRaises(ValidationError) as error:
            workshop.full_clean()

        self.assertIn('owner', error.exception.message_dict)
        workshop.refresh_from_db()
        self.assertEqual(workshop.owner, self.owner)

    def test_direct_writes_reject_invalid_owner_roles(self):
        customer = User.objects.create_user(username='invalid-direct-owner')
        with self.assertRaises(ValidationError):
            Workshop.objects.create(name='Invalid owner', owner=customer)

        workshop = self.create_workshop()
        workshop.owner = customer
        with self.assertRaises(ValidationError):
            workshop.save(update_fields={'owner_id'})
        workshop.refresh_from_db()
        self.assertEqual(workshop.owner, self.owner)

    def test_owner_role_changes_are_rejected_by_user_forms_and_direct_saves(self):
        self.create_workshop()
        form_class = modelform_factory(User, fields=('role',))
        form = form_class(data={'role': User.Role.CUSTOMER}, instance=self.owner)
        self.assertIn('role', form.errors)

        self.owner.role = User.Role.CUSTOMER
        with self.assertRaises(ValidationError):
            self.owner.save(update_fields={'role'})
        self.owner.refresh_from_db()
        self.assertEqual(self.owner.role, User.Role.WORKSHOP_ADMIN)

    def test_model_form_rejects_a_forged_customer_owner_on_the_server(self):
        customer = User.objects.create_user(username='forged-owner')
        # Generated forms validate submitted owner IDs, not just dropdown choices.
        form_class = modelform_factory(Workshop, fields=('name', 'owner'))
        form = form_class(data={'name': 'Forged ownership', 'owner': customer.pk})

        self.assertFalse(form.is_valid())
        self.assertIn('owner', form.errors)
        self.assertEqual(Workshop.objects.count(), 0)

    def test_owning_a_workshop_does_not_grant_django_admin_privileges(self):
        self.create_workshop()
        self.owner.refresh_from_db()

        self.assertEqual(self.owner.role, User.Role.WORKSHOP_ADMIN)
        self.assertFalse(self.owner.is_staff)
        self.assertFalse(self.owner.is_superuser)

    def test_empty_and_whitespace_only_names_are_rejected(self):
        for name in ('', '   ', '\t\n', None):
            with self.subTest(name=name):
                workshop = Workshop(name=name, owner=self.owner)

                with self.assertRaises(ValidationError) as error:
                    workshop.full_clean()

                self.assertIn('name', error.exception.message_dict)

    def test_invalid_email_is_rejected(self):
        workshop = Workshop(name='Invalid contact', owner=self.owner, email='not-an-email')

        with self.assertRaises(ValidationError) as error:
            workshop.full_clean()

        self.assertIn('email', error.exception.message_dict)

    def test_contact_and_location_length_limits_are_validated(self):
        for field, length in (('name', 256), ('phone', 33), ('area', 101), ('city', 101)):
            with self.subTest(field=field):
                workshop = Workshop(**{
                    'name': 'Too long', 'owner': self.owner, field: 'x' * length,
                })

                with self.assertRaises(ValidationError) as error:
                    workshop.full_clean()

                self.assertIn(field, error.exception.message_dict)

    def test_workshop_can_be_created_inactive(self):
        workshop = self.create_workshop(is_active=False)
        workshop.refresh_from_db()

        self.assertFalse(workshop.is_active)

    def test_string_representation_uses_the_name(self):
        workshop = Workshop(name='Dhaka Auto Care', owner=self.owner)

        self.assertEqual(str(workshop), 'Dhaka Auto Care')

    def test_ordering_is_by_name_then_primary_key(self):
        third_owner = User.objects.create_user(
            username='third-workshop-owner', role=User.Role.WORKSHOP_ADMIN,
        )
        last = self.create_workshop(name='Zulu Garage')
        first = self.create_workshop(name='Alpha Garage', owner=self.other_owner)
        second = self.create_workshop(name='Alpha Garage', owner=third_owner)

        self.assertEqual(list(Workshop.objects.all()), [first, second, last])

    def test_update_changes_updated_at_and_preserves_created_at(self):
        workshop = self.create_workshop()
        created_at = workshop.created_at
        later = workshop.updated_at + timedelta(seconds=1)
        # Control the clock so this test never needs to sleep.
        with patch('django.utils.timezone.now', return_value=later):
            workshop.description = 'Updated workshop description.'
            workshop.save()
        workshop.refresh_from_db()

        self.assertEqual(workshop.created_at, created_at)
        self.assertEqual(workshop.updated_at, later)
