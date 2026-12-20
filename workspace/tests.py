from django.test import Client
from django.urls import reverse

from accounts.models import User
from billing.services import create_invoice
from quotations.tests import QuotationFixture

from .models import AccountPreferences, DocumentDefaults


class WorkspaceSettingsTests(QuotationFixture):
    def setUp(self):
        self.client.force_login(self.owner)
        self.customer_client = Client()
        self.customer_client.force_login(self.customer)

    def url(self, section):
        return reverse('workspace:settings_section', args=[section])

    def test_profile_and_password_changes_validate_fields_and_keep_login(self):
        data = {'first_name': 'Example', 'last_name': 'Owner', 'email': 'owner@example.com', 'username': self.owner.username}
        self.assertEqual(self.client.post(self.url('account'), {**data, 'is_staff': 'true'}).status_code, 400)
        self.assertEqual(self.client.post(self.url('account'), data).status_code, 302)
        self.owner.refresh_from_db()
        self.assertEqual((self.owner.first_name, self.owner.is_staff, self.owner.role), ('Example', False, User.Role.WORKSHOP_ADMIN))
        self.owner.set_password('Private-Fictional!2337')
        self.owner.save(update_fields=['password'])
        self.client.force_login(self.owner)
        new_password = 'Separate-Fictional-Password!8961'
        data = {'old_password': 'wrong', 'new_password1': new_password, 'new_password2': new_password}
        self.assertEqual(self.client.post(self.url('password'), data).status_code, 400)
        self.assertEqual(self.client.post(self.url('password'), {**data, 'old_password': 'Private-Fictional!2337'}).status_code, 302)
        self.owner.refresh_from_db()
        self.assertTrue(self.owner.check_password(new_password))
        self.assertEqual(self.client.get(self.url('account')).status_code, 200)

    def test_settings_are_role_scoped_and_preferences_default_to_in_app(self):
        self.assertContains(self.customer_client.get(self.url('notifications')), 'Quotation updates')
        self.assertNotContains(self.customer_client.get(self.url('notifications')), 'Inventory alerts')
        self.assertEqual(self.customer_client.post(self.url('notifications'), {'inventory_alerts': 'on'}).status_code, 400)
        self.assertEqual(self.customer_client.post(self.url('notifications'), {'booking_updates': 'on'}).status_code, 302)
        preferences = AccountPreferences.objects.get(account=self.customer)
        self.assertTrue(preferences.booking_updates)
        self.assertFalse(preferences.quotation_updates)
        self.assertFalse(AccountPreferences.objects.filter(account=self.owner).exists())
        self.assertEqual(self.customer_client.get(self.url('documents')).status_code, 404)
        self.assertEqual(self.customer_client.get(self.url('assistant')).status_code, 404)
        with self.settings(GEMINI_ALLOWED_WORKSHOP_IDS=str(self.workshop.pk)):
            self.assertEqual(self.client.post(self.url('assistant'), {'assistant_mode': 'voice', 'spoken_replies': 'on'}).status_code, 302)
            home = self.client.get(reverse('workshops:dashboard'))
            self.assertContains(home, 'data-default-mode="voice"')
            self.assertContains(home, 'data-voice checked')
            self.assertContains(home, 'Start Voice Mode')
            self.assertEqual(self.client.post(reverse('workspace:clear_assistant')).status_code, 302)

    def test_document_defaults_apply_to_new_documents_and_preserve_snapshots(self):
        data = {'quotation_validity_days': 21, 'quotation_terms': 'Original terms',
                'invoice_footer': 'Original footer', 'payment_instructions': 'Fictional payment instructions'}
        self.assertEqual(self.client.post(self.url('documents'), {**data, 'workshop': self.other_workshop.pk}).status_code, 400)
        self.assertEqual(self.client.post(self.url('documents'), data).status_code, 302)
        from quotations.services import create_quote
        quote, _ = create_quote(self.owner, self.job.pk)
        invoice, _ = create_invoice(self.owner, self.job.pk)
        self.assertEqual((quote.validity_days, quote.terms, invoice.footer), (21, 'Original terms', 'Original footer'))
        self.assertEqual(self.client.post(self.url('documents'), {**data, 'invoice_footer': 'Updated footer'}).status_code, 302)
        invoice.refresh_from_db()
        self.assertEqual(invoice.footer, 'Original footer')
        self.assertFalse(DocumentDefaults.objects.filter(workshop=self.other_workshop).exists())
