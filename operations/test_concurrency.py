from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from secrets import token_urlsafe
from threading import Barrier

from django.db import connection, connections
from django.test import TransactionTestCase, skipUnlessDBFeature
from django.utils import timezone

from job_cards.models import JobCard
from notifications.alerts import check_alerts
from notifications.models import Notification
from quotations.models import Quotation

from .demo_data import ACCOUNTS, seed_dataset
from .middleware import attempt


@skipUnlessDBFeature('has_select_for_no_key_update')
class PostgreSQLReleaseConcurrencyTests(TransactionTestCase):
    def concurrent(self, action, workers):
        ready = Barrier(workers)

        def perform(index):
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET lock_timeout = '5s'")
                ready.wait(timeout=5)
                return action()
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=workers) as pool:
            return list(pool.map(perform, range(workers), timeout=12))

    def test_login_counter_is_shared_across_parallel_connections(self):
        now = timezone.now()
        results = self.concurrent(lambda: attempt('rate-fixture', 'test', 2, now=now), workers=4)
        self.assertEqual(results.count(None), 2)
        self.assertTrue(all(wait > 0 for wait in results if wait is not None))

    def test_parallel_alert_jobs_leave_one_notification_per_event(self):
        seed_dataset({key: token_urlsafe(24) for key in ACCOUNTS})
        quote = Quotation.objects.filter(status=Quotation.Status.SENT).first()
        now = timezone.now()
        Quotation.objects.filter(pk=quote.pk).update(sent_at=now - timedelta(days=2), expires_at=now - timedelta(days=1))
        JobCard.objects.filter(pk=quote.job_id).update(estimated_completion=now - timedelta(hours=1))
        self.concurrent(check_alerts, workers=2)
        self.assertEqual(Notification.objects.filter(event_key=f'quotation:{quote.pk}:expired').count(), 1)
        self.assertEqual(Notification.objects.filter(event_key__startswith=f'overdue:{quote.job_id}:').count(), 1)
