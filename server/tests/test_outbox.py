from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from app.application.analytics.service import energy_series
from app.application.nutrition.service import create_meal, add_water, get_water_day, set_water_total
from app.application.profile.privacy import delete_data, export_data
from app.infrastructure.db import database
from app.infrastructure.db.database import connect, migrate
from app.infrastructure.db.seed import seed
from app.shared.util import new_id, as_json
from app.shared.errors import ApiError
from app.workers import outbox


class OutboxTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'outbox.sqlite3'
        self.environment = patch.dict(os.environ, {'NUTRIPULSE_DB': str(self.path)})
        self.environment.start()
        migrate()
        seed()
        self.meal = create_meal({'local_date': '2020-01-01', 'meal_type': 'lunch', 'items': [
            {'display_name': 'Synthetic', 'amount': 1, 'unit': '份', 'kcal': 100}]})
        energy_series('2020-01-01', '2020-01-01')

    def tearDown(self):
        self.environment.stop()
        self.temp.cleanup()

    def state(self):
        with connect() as db:
            return {'events': [dict(row) for row in db.execute('SELECT * FROM outbox_events ORDER BY rowid')],
                    'receipts': [dict(row) for row in db.execute('SELECT * FROM outbox_consumptions')],
                    'cache': [dict(row) for row in db.execute('SELECT * FROM daily_energy_snapshots')]}

    def test_delivery_commits_receipt_and_cache_invalidation_together(self):
        event = self.state()['events'][0]
        result = outbox.process_one()
        state = self.state()
        self.assertEqual((result['id'], result['status']), (event['id'], 'DONE'))
        self.assertEqual(state['cache'], [])
        self.assertEqual(len(state['receipts']), 1)
        self.assertEqual(state['receipts'][0]['event_id'], event['id'])
        self.assertTrue(state['events'][0]['processed_at'].endswith('+00:00'))
        self.assertIsNone(outbox.process_one())
        self.assertEqual(energy_series('2020-01-01', '2020-01-01')['series'][0]['intake_kcal'], 100)

    def test_duplicate_delivery_uses_durable_receipt_without_repeating_the_effect(self):
        outbox.process_one()
        energy_series('2020-01-01', '2020-01-01')
        with connect() as db:
            db.execute("UPDATE outbox_events SET status='PENDING'")
        with patch.object(outbox, '_invalidate', side_effect=AssertionError('must not run twice')):
            result = outbox.process_one()
        self.assertTrue(result['duplicate'])
        self.assertEqual(len(self.state()['receipts']), 1)
        self.assertEqual(len(self.state()['cache']), 1)

    def test_transient_failure_rolls_back_effect_and_waits_for_persisted_due_time(self):
        before = self.state()
        error = sqlite3.OperationalError('PRIVATE_SQL_MESSAGE')
        error.sqlite_errorcode = sqlite3.SQLITE_BUSY
        error.sqlite_errorname = 'SQLITE_BUSY'
        original = outbox._invalidate

        def fail(db, event):
            original(db, event)
            raise error

        now = datetime(2020, 1, 1, tzinfo=timezone.utc)
        with patch.object(outbox, 'datetime') as clock, patch.object(outbox, '_invalidate', side_effect=fail):
            clock.now.return_value = now
            result = outbox.process_one()
            self.assertEqual(result['next_retry_at'], (now + timedelta(seconds=1)).isoformat(timespec='seconds'))
            self.assertIsNone(outbox.process_one())
        state = self.state()
        self.assertEqual((state['events'][0]['status'], state['events'][0]['retry_count']), ('RETRY', 1))
        self.assertEqual(state['receipts'], [])
        self.assertEqual(state['cache'], before['cache'])
        self.assertNotIn('PRIVATE_SQL_MESSAGE', json.dumps(state))
        with patch.object(outbox, 'datetime') as clock:
            clock.now.return_value = now + timedelta(seconds=1)
            self.assertEqual(outbox.process_one()['status'], 'DONE')

    def test_bounded_exponential_retries_finish_in_dead_letter(self):
        error = sqlite3.OperationalError('synthetic transient')
        error.sqlite_errorcode = sqlite3.SQLITE_BUSY
        error.sqlite_errorname = 'SQLITE_BUSY'
        now = datetime(2020, 1, 1, tzinfo=timezone.utc)
        with patch.object(outbox, 'datetime') as clock, patch.object(outbox, '_invalidate', side_effect=error):
            for attempt in range(1, 6):
                clock.now.return_value = now
                result = outbox.process_one()
                self.assertEqual(result['retry_count'], attempt)
                if attempt < 5:
                    due = now + timedelta(seconds=2 ** (attempt - 1))
                    self.assertEqual(result['next_retry_at'], due.isoformat(timespec='seconds'))
                    now = due
                else:
                    self.assertEqual((result['status'], result['next_retry_at']), ('DEAD', None))
            self.assertIsNone(outbox.process_one())

    def test_invalid_events_are_retained_as_dead_letters_without_blocking_valid_work(self):
        with connect() as db:
            db.execute('DELETE FROM outbox_events')
            for kind, payload in [('MealLogged', '{broken'), ('MealLogged', '[]'),
                                  ('MealLogged', '{}'), ('MealLogged', '{"local_date":"2020-02-30"}'),
                                  ('UnknownEvent', '{}')]:
                db.execute('INSERT INTO outbox_events(id,event_type,aggregate_id,payload_json) VALUES (?,?,?,?)',
                           (new_id(), kind, 'qa', payload))
            db.execute('INSERT INTO outbox_events(id,event_type,aggregate_id,payload_json) VALUES (?,?,?,?)',
                       (new_id(), 'MealLogged', self.meal['id'], as_json({'local_date': '2020-01-01'})))
        for _ in range(5):
            self.assertEqual(outbox.process_one()['status'], 'DEAD')
        self.assertEqual(outbox.process_one()['status'], 'DONE')
        state = self.state()
        self.assertEqual(len(state['events']), 6)
        self.assertEqual(len(state['receipts']), 1)
        self.assertEqual(state['events'][4]['last_error_code'], 'UNSUPPORTED_EVENT')

    def test_parallel_consumers_commit_one_receipt_for_one_event(self):
        barrier = threading.Barrier(2)

        def process():
            barrier.wait(timeout=5)
            return outbox.process_one()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(process) for _ in range(2)]
            results = [future.result(timeout=15) for future in futures]
        self.assertEqual(len([result for result in results if result is not None]), 1)
        self.assertEqual(len(self.state()['receipts']), 1)

    def test_process_crash_before_commit_leaves_event_and_effect_ready_for_restart(self):
        before = self.state()
        script = '''import os
from app.workers import outbox
original = outbox._invalidate
def crash(db, event):
    original(db, event)
    os._exit(23)
outbox._invalidate = crash
outbox.process_one()
'''
        result = subprocess.run([sys.executable, '-c', script], cwd=database.SERVER_ROOT,
                                env=os.environ.copy(), capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 23, result.stderr.decode(errors='replace'))
        self.assertEqual(self.state(), before)
        self.assertEqual(outbox.process_one()['status'], 'DONE')
        self.assertEqual(len(self.state()['receipts']), 1)

    def test_privacy_erasure_serializes_with_delivery_and_clears_receipts(self):
        entered, release = threading.Event(), threading.Event()
        original = outbox._invalidate

        def held(db, event):
            entered.set()
            if not release.wait(5):
                raise TimeoutError('QA release timed out')
            original(db, event)

        with patch.object(outbox, '_invalidate', side_effect=held), ThreadPoolExecutor(max_workers=2) as pool:
            delivery = pool.submit(outbox.process_one)
            try:
                self.assertTrue(entered.wait(5))
                erasure = pool.submit(delete_data, 'diet', 'DELETE_DIET')
            finally:
                release.set()
            delivery.result(timeout=15)
            erasure.result(timeout=15)
        state = self.state()
        self.assertEqual(state, {'events': [], 'receipts': [], 'cache': []})
        self.assertIsNone(outbox.process_one())

    def test_running_worker_delivers_and_stops_without_leaving_a_live_thread(self):
        observed = threading.Event()
        original = outbox._invalidate

        def delivered(db, event):
            original(db, event)
            observed.set()

        with patch.object(outbox, '_invalidate', side_effect=delivered):
            stop, thread = outbox.start_outbox_worker()
            try:
                self.assertTrue(observed.wait(5))
            finally:
                stop.set()
                thread.join(timeout=10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.state()['events'][0]['status'], 'DONE')

    def test_water_events_follow_idempotency_and_receipts_are_exported(self):
        key = new_id()
        for _ in range(2):
            add_water({'local_date': '2020-01-01', 'amount_ml': 200}, key)
        set_water_total('2020-01-01', {'version': get_water_day('2020-01-01')['version'], 'total_ml': 100})
        for _ in range(3):
            self.assertEqual(outbox.process_one()['status'], 'DONE')
        self.assertIsNone(outbox.process_one())
        exported = export_data('diet')['tables']
        self.assertEqual(len(exported['outbox_consumptions']), 3)
        self.assertEqual({row['event_type'] for row in exported['outbox_events']},
                         {'MealLogged', 'WaterLogged', 'WaterAdjusted'})

    def test_device_event_invalidates_its_single_user_cache_contract(self):
        energy_series('2020-01-02', '2020-01-02')
        with connect() as db:
            db.execute('DELETE FROM outbox_events')
            db.execute('INSERT INTO outbox_events(id,event_type,aggregate_id,payload_json) VALUES (?,?,?,?)',
                       (new_id(), 'DeviceSamplesImported', 'qa-connection', '{"count":1,"updated":0}'))
        self.assertEqual(outbox.process_one()['status'], 'DONE')
        self.assertEqual(self.state()['cache'], [])

    def test_dead_letter_can_be_explicitly_requeued_without_recreating_event(self):
        with patch.object(outbox, '_invalidate', side_effect=RuntimeError('synthetic permanent failure')):
            result = outbox.process_one()
        self.assertEqual(result['status'], 'DEAD')
        ident = result['id']
        payload = self.state()['events'][0]['payload_json']
        self.assertEqual(outbox.requeue_dead(ident), {'id': ident, 'status': 'PENDING'})
        with self.assertRaises(ApiError):
            outbox.requeue_dead(ident)
        with self.assertRaises(ApiError):
            outbox.requeue_dead('not-an-id')
        self.assertEqual(outbox.process_one()['status'], 'DONE')
        state = self.state()
        self.assertEqual((len(state['events']), len(state['receipts'])), (1, 1))
        self.assertEqual(state['events'][0]['payload_json'], payload)

    def test_operator_cli_requires_explicit_existing_database_and_reports_without_payload(self):
        script = database.SERVER_ROOT / 'tools' / 'outbox.py'
        result = subprocess.run([sys.executable, str(script), '--db', str(self.path), 'drain'],
                                capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
        self.assertEqual(json.loads(result.stdout)[0]['status'], 'DONE')
        status = subprocess.run([sys.executable, str(script), '--db', str(self.path), 'status'],
                                capture_output=True, timeout=20)
        self.assertEqual(json.loads(status.stdout)['counts'], {'DONE': 1})
        absent = Path(self.temp.name) / 'must-not-create.sqlite3'
        failure = subprocess.run([sys.executable, str(script), '--db', str(absent), 'drain'],
                                 capture_output=True, timeout=20)
        self.assertNotEqual(failure.returncode, 0)
        self.assertFalse(absent.exists())

    def test_upgrade_keeps_existing_event_payload_and_allows_durable_delivery(self):
        migrations = Path(self.temp.name) / 'old-migrations'
        migrations.mkdir()
        for migration in database.MIGRATIONS.glob('*.sql'):
            if migration.name < '040':
                shutil.copyfile(migration, migrations / migration.name)
        with patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'legacy.sqlite3')}):
            with patch.object(database, 'MIGRATIONS', migrations):
                migrate()
                create_meal({'local_date': '2020-01-01', 'meal_type': 'lunch', 'items': [
                    {'display_name': 'Synthetic legacy', 'amount': 1, 'unit': '份', 'kcal': 70}]})
                with connect() as db:
                    original = dict(db.execute('SELECT * FROM outbox_events').fetchone())
            migrate()
            with connect() as db:
                upgraded = dict(db.execute('SELECT * FROM outbox_events').fetchone())
            self.assertTrue(all(upgraded[key] == value for key, value in original.items()))
            self.assertEqual(outbox.process_one()['status'], 'DONE')
