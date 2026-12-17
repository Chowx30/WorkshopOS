from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.db import connections
from django.db.utils import ConnectionHandler
from django.test import SimpleTestCase

from accounts.models import User
from workshops.models import Workshop

from . import linking
from .models import WorkshopCustomer, WorkshopCustomerLinkCode


class ConcurrentLinkTests(SimpleTestCase):
    databases = {'default'}

    def test_only_one_account_claims_a_code_when_both_have_read_it(self):
        original = connections['default']
        with TemporaryDirectory(prefix='workshopos-link-race-') as directory:
            database = Path(directory) / 'link-race.sqlite3'

            def connection():
                return ConnectionHandler({'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': str(database)}})['default']

            disposable = connection()
            connections['default'] = disposable
            try:
                with disposable.schema_editor() as editor:
                    for model in (ContentType, Permission, Group, User, Workshop, WorkshopCustomer, WorkshopCustomerLinkCode):
                        editor.create_model(model)
                owner = User.objects.create_user(username='link-race-owner', role=User.Role.WORKSHOP_ADMIN)
                accounts = [User.objects.create_user(username=f'link-race-customer-{index}') for index in (1, 2)]
                workshop = Workshop.objects.create(owner=owner, name='Fictional race workshop')
                customer = WorkshopCustomer.objects.create(workshop=workshop, full_name='Fictional customer', phone='01700000000')
                code, _ = linking.issue_link_code(owner, customer.pk)
                digest = linking.code_digest(code)
                barrier = Barrier(2)
                claim = linking._claim_link

                def simultaneous_claim(*args):
                    # Both connections have seen the code as available before either can claim it.
                    barrier.wait(timeout=5)
                    return claim(*args)

                def redeem(account):
                    worker = connection()
                    connections['default'] = worker
                    try:
                        linking.redeem_link_code(account, digest)
                    except linking.LinkUnavailable:
                        return None
                    else:
                        return account.pk
                    finally:
                        worker.close()

                with patch.object(linking, '_claim_link', side_effect=simultaneous_claim), ThreadPoolExecutor(max_workers=2) as pool:
                    outcomes = list(pool.map(redeem, accounts))

                self.assertEqual(outcomes.count(None), 1)
                customer.refresh_from_db()
                self.assertIn(customer.account_id, outcomes)
                self.assertIsNotNone(customer.link_code.consumed_at)
            finally:
                disposable.close()
                connections['default'] = original
