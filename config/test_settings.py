import os
import runpy
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase


class ReleaseSettingsTests(SimpleTestCase):
    def settings_for(self, database_url, **environment):
        with patch.dict(os.environ, {'SECRET_KEY': 'fictional-settings-check', 'DATABASE_URL': database_url, **environment}, clear=True):
            with patch('dotenv.load_dotenv'):
                return runpy.run_path(Path(__file__).with_name('settings.py'))

    def test_database_requires_tls_without_weakening_explicit_certificate_verification(self):
        database = 'postgresql://fixture@localhost:55433/fixture'
        for value in ('', 'allow', 'prefer', 'disable', 'require', 'verify-ca', 'verify-full'):
            with self.subTest(sslmode=value):
                suffix = f'?sslmode={value}&sslrootcert=/tmp/fictional-root.crt' if value else ''
                options = self.settings_for(database + suffix)['DATABASES']['default']['OPTIONS']
                self.assertEqual(options['sslmode'], value if value.startswith('verify-') else 'require')
                if value:
                    self.assertEqual(options['sslrootcert'], '/tmp/fictional-root.crt')
        self.assertNotIn('sslmode', self.settings_for('sqlite:///:memory:')['DATABASES']['default'].get('OPTIONS', {}))

    def test_https_and_proxy_options_are_independent_of_local_defaults(self):
        database = 'sqlite:///:memory:'
        default = self.settings_for(database)
        for key in ('SECURE_SSL_REDIRECT', 'SESSION_COOKIE_SECURE', 'CSRF_COOKIE_SECURE'):
            self.assertFalse(default[key])
        self.assertNotIn('SECURE_PROXY_SSL_HEADER', self.settings_for(database, WORKSHOPOS_TRUST_HTTPS_PROXY='True'))
        https = self.settings_for(
            database, WORKSHOPOS_REQUIRE_HTTPS='True', WORKSHOPOS_HSTS_SECONDS='300',
            CSRF_TRUSTED_ORIGINS=' https://fixture.example.invalid, ', WORKSHOPOS_TRUST_HTTPS_PROXY='True',
        )
        for key in ('SECURE_SSL_REDIRECT', 'SESSION_COOKIE_SECURE', 'CSRF_COOKIE_SECURE'):
            self.assertTrue(https[key])
        self.assertEqual(https['SECURE_HSTS_SECONDS'], 300)
        self.assertEqual(https['SECURE_PROXY_SSL_HEADER'], ('HTTP_X_FORWARDED_PROTO', 'https'))
        self.assertEqual(https['CSRF_TRUSTED_ORIGINS'], ['https://fixture.example.invalid'])
