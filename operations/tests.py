import json
import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from io import StringIO
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, connection
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from assistant.models import GeminiWebQuota
from assistant.results import ToolError
from assistant.web_state import use_provider_budget
from billing.models import Invoice
from bookings.models import ServiceBooking
from config.deploy_static import ReleaseStaticStorage
from inventory.models import InventoryItem
from job_cards.models import JobCard, JobStockMovement
from notifications.models import Notification
from quotations.models import Quotation
from quotations.tests import QuotationFixture
from workshops.models import Workshop

from .demo_data import ACCOUNTS, DATASET, seed_dataset
from .logging import SafeRequestLog
from .middleware import client_address
from .models import DemoDataset, RequestLimit


class ReleaseStaticTests(SimpleTestCase):
    def test_manifest_resolves_relative_dependencies_in_mjs_files(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'main.mjs').write_text("import { ready } from './voice.mjs';\n", encoding='utf-8')
            (root / 'voice.mjs').write_text('export const ready = true;\n', encoding='utf-8')
            storage = ReleaseStaticStorage(location=directory, base_url='/static/')
            paths = {name: (storage, name) for name in ('main.mjs', 'voice.mjs')}
            for _, _, result in storage.post_process(paths):
                if isinstance(result, Exception):
                    raise result
            script = (root / storage.stored_name('main.mjs')).read_text(encoding='utf-8')
            self.assertIn(f'./{storage.stored_name("voice.mjs")}', script)


@override_settings(WORKSHOPOS_AUTH_LIMITS=True)
class ReleaseAuthTests(TestCase):
    def csrf_form(self, url):
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(client.get(url).status_code, 200)
        return client, {'csrfmiddlewaretoken': client.cookies['csrftoken'].value}

    def test_normal_and_admin_login_share_counter_across_independent_sessions_and_expire(self):
        password = token_urlsafe(18)
        User.objects.create_user(username='rate-fixture', password=password)
        public = reverse('accounts:login')
        admin = reverse('admin:login')
        web, web_csrf = self.csrf_form(public)
        staff, staff_csrf = self.csrf_form(admin)
        for _ in range(4):
            self.assertEqual(web.post(public, {**web_csrf, 'username': 'rate-fixture', 'password': 'invalid', 'account_type': 'customer'}).status_code, 200)
            self.assertEqual(staff.post(admin, {**staff_csrf, 'username': 'RATE-FIXTURE', 'password': 'invalid'}).status_code, 200)
        blocked = staff.post(admin, {**staff_csrf, 'username': 'rate-fixture', 'password': password})
        self.assertEqual(blocked.status_code, 429)
        self.assertGreater(int(blocked['Retry-After']), 0)
        self.assertNotContains(blocked, password, status_code=429)
        other = web.post(public, {**web_csrf, 'username': 'rate-fixture', 'password': password, 'account_type': 'customer'},
                         REMOTE_ADDR='192.0.2.25')
        self.assertEqual(other.status_code, 302)
        RequestLimit.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        web_csrf['csrfmiddlewaretoken'] = web.cookies['csrftoken'].value
        resumed = web.post(public, {**web_csrf, 'username': 'rate-fixture', 'password': password, 'account_type': 'customer'})
        self.assertEqual(resumed.status_code, 302)

    def test_missing_csrf_is_rejected_before_charging_registration_attempts(self):
        url = reverse('accounts:register')
        client, csrf = self.csrf_form(url)
        self.assertEqual(client.post(url, {'username': 'never-consumed'}).status_code, 403)
        self.assertFalse(RequestLimit.objects.exists())
        for _ in range(6):
            self.assertEqual(client.post(url, {**csrf, 'username': ''}).status_code, 200)
        self.assertEqual(client.post(reverse('accounts:workshop_register'), csrf).status_code, 429)
        self.assertFalse(User.objects.exists())

    def test_demo_modes_hide_and_deny_registration_and_gate_initial_access(self):
        with self.settings(WORKSHOPOS_REGISTRATION='closed'):
            self.assertNotContains(self.client.get(reverse('accounts:login')), 'signup-options')
            for route in ('accounts:register', 'accounts:workshop_register'):
                self.assertEqual(self.client.get(reverse(route)).status_code, 403)
                self.assertEqual(self.client.post(reverse(route)).status_code, 403)
        with self.settings(WORKSHOPOS_REGISTRATION='customers'):
            self.assertEqual(self.client.get(reverse('accounts:register')).status_code, 200)
            self.assertEqual(self.client.get(reverse('accounts:workshop_register')).status_code, 403)
        with self.settings(WORKSHOPOS_SITE_OPEN=False), self.assertNumQueries(0):
            self.assertEqual(self.client.get(reverse('accounts:login')).status_code, 503)
            self.assertEqual(self.client.get(reverse('healthz')).json(), {'status': 'ok'})

    def test_proxy_ip_is_opt_in_and_prefers_only_the_last_forwarded_address(self):
        request = RequestFactory().get('/', REMOTE_ADDR='127.0.0.1',
                                       HTTP_X_FORWARDED_FOR='192.0.2.10, 192.0.2.20')
        self.assertEqual(client_address(request), '127.0.0.1')
        with self.settings(WORKSHOPOS_TRUST_CLIENT_IP=True):
            self.assertEqual(client_address(request), '192.0.2.20')

    @override_settings(SECURE_SSL_REDIRECT=True, SECURE_PROXY_SSL_HEADER=('HTTP_X_FORWARDED_PROTO', 'https'),
                       SESSION_COOKIE_SECURE=True, CSRF_COOKIE_SECURE=True, SECURE_HSTS_SECONDS=300)
    def test_https_proxy_origin_and_cookie_security(self):
        url = reverse('accounts:login')
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(client.get(url).status_code, 301)
        page = client.get(url, HTTP_X_FORWARDED_PROTO='https')
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.headers['Strict-Transport-Security'], 'max-age=300')
        self.assertTrue(page.cookies['csrftoken']['secure'])
        self.assertEqual(page.headers['X-Frame-Options'], 'DENY')
        csrf = page.cookies['csrftoken'].value
        password = token_urlsafe(18)
        User.objects.create_user(username='https-fixture', password=password)
        data = {'csrfmiddlewaretoken': csrf, 'username': 'https-fixture', 'password': password, 'account_type': 'customer'}
        denied = client.post(url, data, HTTP_HOST='testserver', HTTP_X_FORWARDED_PROTO='https', HTTP_ORIGIN='https://untrusted.invalid')
        self.assertEqual(denied.status_code, 403)
        accepted = client.post(url, data, HTTP_HOST='testserver', HTTP_X_FORWARDED_PROTO='https', HTTP_ORIGIN='https://testserver')
        self.assertEqual(accepted.status_code, 302)
        self.assertTrue(accepted.cookies['sessionid']['secure'])
        self.assertTrue(accepted.cookies['sessionid']['httponly'])
        self.assertEqual(client.get(reverse('accounts:logout'), HTTP_X_FORWARDED_PROTO='https').status_code, 405)

    def test_error_responses_and_log_filter_exclude_input(self):
        from operations.views import bad_request, forbidden, not_found, server_error
        secret = 'fictional-unrendered-request-data'
        request = RequestFactory().get(f'/bad/?input={secret}')
        for handler, status in ((bad_request, 400), (forbidden, 403), (not_found, 404), (server_error, 500)):
            response = handler(request) if status == 500 else handler(request, ValueError(secret))
            self.assertNotContains(response, secret, status_code=status)
            self.assertEqual(response.headers['Cache-Control'], 'no-store')
        record = logging.LogRecord('django.request', logging.ERROR, __file__, 0, '%s', (secret,), None)
        with self.assertRaises(ValueError):
            try:
                raise ValueError(secret)
            except ValueError as error:
                record.exc_info = (type(error), error, error.__traceback__)
                SafeRequestLog().filter(record)
                self.assertNotIn(secret, record.getMessage())
                self.assertIsNone(record.exc_info)
                raise


class AlertEndpointTests(QuotationFixture):
    def test_bearer_https_post_and_duplicate_alerts(self):
        endpoint = reverse('operational_alerts')
        client = Client(enforce_csrf_checks=True)
        token = token_urlsafe(32)
        quote = self.send(self.draft())
        now = timezone.now()
        Quotation.objects.filter(pk=quote.pk).update(sent_at=now - timedelta(days=2), expires_at=now - timedelta(days=1))
        JobCard.objects.filter(pk=self.job.pk).update(estimated_completion=now - timedelta(hours=1))
        self.assertEqual(client.post(endpoint, secure=True).status_code, 404)
        with self.settings(WORKSHOPOS_ALERT_TOKEN=token):
            self.assertEqual(client.get(endpoint, secure=True).status_code, 405)
            self.assertEqual(client.post(endpoint, HTTP_AUTHORIZATION=f'Bearer {token}').status_code, 403)
            client.force_login(self.owner)
            self.assertEqual(client.post(endpoint, secure=True).status_code, 403)
            self.assertEqual(client.post(endpoint, '{}', content_type='application/json', secure=True,
                                         HTTP_AUTHORIZATION=f'Bearer {token}').status_code, 400)
            for _ in range(2):
                result = client.generic('POST', endpoint, secure=True, HTTP_AUTHORIZATION=f'Bearer {token}')
                self.assertEqual((result.status_code, result.content), (204, b''))
        self.assertEqual(Notification.objects.filter(recipient=self.owner).count(), 2)
        quote.refresh_from_db()
        self.assertEqual(quote.status, Quotation.Status.EXPIRED)


class ReleaseBudgetTests(TestCase):
    @override_settings(GEMINI_WEB_REQUESTS_PER_DAY=2, GEMINI_WEB_REQUESTS_PER_MINUTE=8)
    def test_daily_budget_spans_sessions_and_does_not_spend_minute_allowance_on_denial(self):
        moment = datetime(2026, 12, 20, 7, 56, tzinfo=UTC)
        use_provider_budget(moment)
        use_provider_budget(moment)
        with self.assertRaises(ToolError) as failure:
            use_provider_budget(moment)
        self.assertEqual(failure.exception.code, 'web_daily_limit')
        self.assertEqual(GeminiWebQuota.objects.get(pk=1).requests, 2)
        use_provider_budget(moment + timedelta(minutes=5))
        self.assertEqual(GeminiWebQuota.objects.get(pk=2).requests, 1)


class DemoSeedTests(TestCase):
    def credentials(self):
        return {key: token_urlsafe(28) for key in ACCOUNTS}

    def test_dry_run_seed_rerun_and_financial_lifecycle_preserve_existing_records(self):
        existing_owner = User.objects.create(username='northstar-fixture', role=User.Role.WORKSHOP_ADMIN)
        existing = Workshop.objects.create(name='Northstar Auto Service', owner=existing_owner)
        target = {'engine': 'sqlite', 'name': str(connection.settings_dict['NAME'])}
        output = StringIO()
        call_command('seed_faculty_demo', **target, dry_run=True, stdout=output)
        self.assertEqual(Workshop.objects.count(), 1)
        self.assertFalse(DemoDataset.objects.exists())
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'passwords'
            credentials = self.credentials()
            path.write_text(json.dumps(credentials))
            path.chmod(0o600)
            call_command('seed_faculty_demo', **target, apply=True, password_file=str(path), stdout=output)
            for password in credentials.values():
                self.assertNotIn(password, output.getvalue())
        manifest = DemoDataset.objects.get(pk=DATASET)
        owned = Workshop.objects.filter(pk__in=manifest.workshop_ids)
        self.assertEqual(owned.count(), 2)
        names = (User, Workshop, JobCard, Invoice, JobStockMovement, Notification, Quotation, ServiceBooking)
        counts = {model: model.objects.count() for model in names}
        call_command('seed_faculty_demo', **target, apply=True, stdout=output)
        self.assertEqual({model: model.objects.count() for model in names}, counts)
        self.assertEqual(Workshop.objects.get(pk=existing.pk).name, 'Northstar Auto Service')
        self.assertEqual(set(ServiceBooking.objects.values_list('status', flat=True)),
                         {'converted', 'accepted', 'cancelled', 'rejected', 'pending'})
        self.assertEqual(set(JobCard.objects.values_list('status', flat=True)), set(JobCard.Status.values))
        self.assertEqual(set(Quotation.objects.values_list('status', flat=True)), {'approved', 'draft', 'sent', 'superseded'})
        issued = Invoice.objects.filter(issued_at__isnull=False)
        self.assertEqual(issued.count(), 4)
        self.assertEqual(sorted(invoice.outstanding for invoice in issued),
                         [Decimal('0.00'), Decimal('0.00'), Decimal('575.00'), Decimal('575.00')])
        self.assertEqual(list(InventoryItem.objects.filter(part_name='Brake pad kit').values_list('quantity', flat=True)), [8, 8])

    def test_failed_seed_rolls_back_anchors_and_mismatched_target_cannot_migrate(self):
        with patch('operations.demo_data.populate_workshop', side_effect=IntegrityError):
            with self.assertRaises(IntegrityError):
                seed_dataset(self.credentials())
        self.assertFalse(DemoDataset.objects.exists())
        self.assertFalse(User.objects.exists())
        with self.assertRaisesMessage(CommandError, 'does not match'):
            call_command('verify_migrate', engine='sqlite', name='/tmp/wrong-workshopos-fixture.sqlite3', apply=True)

    def test_conflicting_username_is_not_adopted(self):
        User.objects.create(username=ACCOUNTS['tejgaon_owner'][0])
        with self.assertRaisesMessage(CommandError, 'matching dataset marker'):
            call_command('seed_faculty_demo', engine='sqlite', name=str(connection.settings_dict['NAME']), dry_run=True)
        self.assertFalse(DemoDataset.objects.exists())
