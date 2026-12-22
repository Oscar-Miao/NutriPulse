from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from app.application.fitness import body_history, body_sync, device
from app.infrastructure.db import database
from app.application.profile.privacy import delete_data, export_data
from app.infrastructure.db.database import connect, migrate
from app.infrastructure.db.seed import seed
from app.shared.errors import ApiError
from app.shared.util import new_id
from tests.device_fixture import source_origin


class BodySyncTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'sync.sqlite3')})
        self.environment.start()
        migrate(); seed()
        self.connection = device.connect_device({'provider': 'health_connect', 'scopes': list(body_sync.PERMISSIONS.values())})['id']

    def tearDown(self):
        self.environment.stop(); self.temp.cleanup()

    def state(self, kind='body_weight'):
        return next(row for row in body_sync.context(self.connection)['items'] if row['record_type'] == kind)

    def cursor(self, **changes):
        return {'phase': 'CHANGES', 'changes_token': 'base', 'page_token': None, 'run_id': 'a' * 32,
                'start_at': '2019-01-01T00:00:00Z', 'end_at': '2021-01-01T00:00:00Z', 'history_mode': 'recent'} | changes

    def sample(self, ident='one', revision=1, value=70, kind='body_weight', **changes):
        return {'external_id': body_sync.PREFIX[kind] + ident, 'sample_type': kind, 'value': value,
                'start_at': '2020-01-01T00:00:00Z', 'local_date': '2020-01-01',
                'source_metadata': source_origin(revision, record=ident)} | changes

    def page(self, samples, after=None, complete=False, kind='body_weight'):
        state = self.state(kind)
        return {'samples': samples, 'sync_page': {'record_type': kind, 'version': state['version'],
                'before_cursor': state['cursor'], 'after_cursor': after or self.cursor(), 'complete': complete}}

    def send(self, data, key=None):
        return device.import_samples(self.connection, data, key or new_id())

    def finish(self, kind='body_weight'):
        return self.send(self.page([], self.cursor(run_id=None, changes_token='caught-up'), True, kind))

    def test_history_then_catchup_commits_progress_and_cleans_seen_inventory(self):
        first = self.send(self.page([self.sample()]))
        self.assertEqual((first['imported'], self.state()['status']), (1, 'PARTIAL'))
        self.finish()
        self.assertEqual((self.state()['status'], self.state()['pages']), ('SUCCEEDED', 2))
        with connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM device_body_sync_seen').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM body_measurements').fetchone()[0], 1)

    def test_frozen_page_retry_is_idempotent_and_key_reuse_cannot_change_content(self):
        page, key = self.page([self.sample()]), new_id()
        result = self.send(page, key)
        state = self.state()
        self.assertEqual(self.send(page, key), result)
        self.assertEqual(self.state(), state)
        with self.assertRaises(ApiError):
            self.send(page | {'samples': [self.sample(value=71)]}, key)
        self.assertEqual(len(export_data('profile')['tables']['body_measurements']), 1)

    def test_bad_later_record_rolls_back_raw_versions_seen_rows_and_cursor(self):
        before = export_data('profile')['tables']
        page = self.page([self.sample(), self.sample('bad', value=True)])
        with self.assertRaises(ApiError): self.send(page)
        self.assertEqual(export_data('profile')['tables'], before)
        self.assertIsNone(self.state()['cursor'])

    def test_old_progress_and_cross_type_records_do_not_advance(self):
        old = self.page([self.sample()])
        self.send(old)
        with self.assertRaises(ApiError) as stale: self.send(old)
        self.assertEqual(stale.exception.status, 409)
        with self.assertRaises(ApiError): self.send(self.page([self.sample(kind='body_fat')]))
        self.assertEqual(self.state()['pages'], 1)

    def test_source_deletion_removes_raw_and_measurement_versions_with_same_cursor_commit(self):
        self.send(self.page([self.sample()]))
        self.finish()
        before = self.state()['cursor']
        self.send(self.page([{'external_id': 'hc-weight-one', 'sample_type': 'body_weight', 'deleted': True}],
                            before | {'changes_token': 'deleted'}, True))
        tables = export_data('profile')['tables']
        self.assertEqual(tables['body_measurements'], [])
        self.assertEqual(tables['device_body_sample_versions'], [])
        self.assertEqual(self.state()['cursor']['changes_token'], 'deleted')

    def test_full_reconciliation_waits_for_catchup_and_preserves_outside_range_and_other_ids(self):
        device.import_samples(self.connection, {'samples': [self.sample('gone'), self.sample('outside',
            start_at='2010-01-01T00:00:00Z', local_date='2010-01-01'), self.sample('manual', external_id='manual-import')]})
        self.send(self.page([self.sample('present')]))
        with connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM device_samples WHERE external_id='hc-weight-gone'").fetchone()[0], 1)
        result = self.finish()
        self.assertEqual((result['deleted'], result['unseen']), (0, 1))
        with connect() as db:
            ids = {row[0] for row in db.execute('SELECT external_id FROM device_samples')}
        self.assertEqual(ids, {'hc-weight-present', 'hc-weight-outside', 'manual-import', 'hc-weight-gone'})
        with connect() as db:
            self.assertEqual(db.execute("SELECT sync_excluded FROM device_samples WHERE external_id='hc-weight-gone'").fetchone()[0], 1)

    def test_snapshot_and_changes_overlap_reports_obsolete_without_overwriting_newer_source(self):
        self.send(self.page([self.sample(revision=2, value=72)]))
        result = self.send(self.page([self.sample()], self.cursor(run_id=None, changes_token='last'), True))
        self.assertEqual(result['obsolete'], 1)
        tables = export_data('profile')['tables']
        self.assertEqual([row['weight_kg'] for row in tables['body_measurements']], [72])
        self.assertEqual(len(tables['device_body_sample_versions']), 1)

    def test_revoke_then_reconnect_rejects_old_receipt_and_old_uncommitted_page(self):
        old, key = self.page([self.sample()]), new_id()
        self.send(old, key)
        device.disconnect(self.connection)
        device.connect_device({'provider': 'health_connect', 'scopes': list(body_sync.PERMISSIONS.values())})
        for request_key in (key, new_id()):
            with self.assertRaises(ApiError) as failure: self.send(old, request_key)
            self.assertEqual(failure.exception.status, 409)
        self.assertIsNone(self.state()['cursor'])

    def test_privacy_epoch_fences_old_page_even_when_health_history_is_retained(self):
        old, key = self.page([self.sample()]), new_id()
        self.send(old, key)
        delete_data('diet', 'DELETE_DIET')
        with self.assertRaises(ApiError): self.send(old, key)
        self.assertEqual(len(export_data('profile')['tables']['body_measurements']), 1)
        self.assertNotIn('cursor', export_data('profile')['tables']['device_body_sync_states'][0])

    def test_explicit_reset_is_idempotent_preserves_history_and_invalidates_prior_session(self):
        old, key = self.page([self.sample()]), new_id()
        self.send(old, key)
        body = {'record_type': 'body_weight', 'version': self.state()['version']}
        reset_key = new_id()
        result = body_sync.reset(self.connection, body, reset_key)
        self.assertEqual(body_sync.reset(self.connection, body, reset_key), result)
        self.assertIsNone(self.state()['cursor'])
        with self.assertRaises(ApiError): self.send(old, key)
        self.assertEqual(len(export_data('profile')['tables']['body_measurements']), 1)

    def test_two_parallel_pages_cannot_both_advance_same_cursor(self):
        page = self.page([self.sample()])
        def send(_):
            try: return self.send(page)
            except ApiError as error: return error
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(send, range(2)))
        self.assertEqual(sum(isinstance(row, ApiError) for row in results), 1)
        self.assertEqual(self.state()['pages'], 1)

    def test_progress_persistence_failure_rolls_back_all_domain_effects(self):
        before = export_data('profile')['tables']
        with connect() as db:
            db.execute("CREATE TRIGGER qa_sync_fail BEFORE UPDATE ON device_body_sync_states BEGIN SELECT RAISE(ABORT,'QA_SYNC_FAILURE'); END")
        with self.assertRaises(sqlite3.IntegrityError): self.send(self.page([self.sample()]))
        self.assertEqual(export_data('profile')['tables'], before)

    def test_malformed_cursor_missing_request_key_and_false_completion_are_rejected(self):
        data = self.page([])
        for page in (data['sync_page'] | {'after_cursor': {}}, data['sync_page'] | {'complete': True},
                     data['sync_page'] | {'after_cursor': self.cursor(start_at='bad')},
                     data['sync_page'] | {'record_type': 'steps'}):
            with self.subTest(page=page), self.assertRaises(ApiError): self.send({'samples': [], 'sync_page': page})
        with self.assertRaises(ApiError): device.import_samples(self.connection, data)
        self.assertEqual(self.state()['status'], 'NOT_STARTED')

    def test_history_scope_and_type_grant_changes_fence_pending_pages(self):
        ungranted = self.page([], self.cursor(history_mode='all', start_at=None))
        with self.assertRaises(ApiError) as denied: self.send(ungranted)
        self.assertEqual(denied.exception.status, 403)
        old, key = self.page([self.sample()]), new_id()
        self.send(old, key)
        device.connect_device({'provider': 'health_connect', 'scopes': [body_sync.PERMISSIONS['body_fat']]})
        self.assertIsNone(self.state()['cursor'])
        with self.assertRaises(ApiError): self.send(old, key)
        with self.assertRaises(ApiError) as denied: self.send(self.page([]))
        self.assertEqual(denied.exception.status, 403)
        device.connect_device({'provider': 'health_connect', 'scopes': list(body_sync.PERMISSIONS.values()) + [body_sync.HISTORY_PERMISSION]})
        result = self.send(self.page([self.sample()], self.cursor(history_mode='all', start_at=None)))
        self.assertEqual(result['duplicates'], 1)
        self.assertEqual(self.state()['cursor']['history_mode'], 'all')

    def test_unseen_quarantine_invalidates_history_cursor_and_observation_restores_current(self):
        device.import_samples(self.connection, {'samples': [self.sample('gone'), self.sample('present')]})
        prior = body_history.history(self.connection, 1)
        self.send(self.page([self.sample('present')]))
        self.finish()
        with self.assertRaises(ApiError) as changed:
            body_history.history(self.connection, 1, prior['next_cursor'])
        self.assertEqual(changed.exception.status, 409)
        history = body_history.history(self.connection)
        gone = next(row for row in history['items'] if row['snapshot']['external_id'] == 'hc-weight-gone')
        self.assertTrue(gone['excluded_from_current'])
        with connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM body_measurements').fetchone()[0], 2)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM current_body_measurements').fetchone()[0], 1)
        result = self.send(self.page([self.sample('gone')], self.state()['cursor'] | {'changes_token': 'restored'}, True))
        self.assertEqual((result['restored'], result['duplicates']), (1, 1))
        self.assertFalse(next(row for row in body_history.history(self.connection)['items']
                              if row['snapshot']['external_id'] == 'hc-weight-gone')['excluded_from_current'])
        with connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM current_body_measurements').fetchone()[0], 2)

    def test_one_change_page_preserves_upsert_deletion_and_reinsertion_order(self):
        self.send(self.page([])); self.finish()
        deletion = {'external_id': 'hc-weight-one', 'sample_type': 'body_weight', 'deleted': True}
        result = self.send(self.page([self.sample(), deletion], self.state()['cursor'] | {'changes_token': 'removed'}, True))
        self.assertEqual((result['imported'], result['deleted']), (1, 1))
        self.assertEqual(export_data('profile')['tables']['body_measurements'], [])
        result = self.send(self.page([deletion, self.sample(revision=2, value=72)],
                                    self.state()['cursor'] | {'changes_token': 'reinserted'}, True))
        self.assertEqual((result['deleted'], result['imported']), (0, 1))
        self.assertEqual(export_data('profile')['tables']['body_measurements'][0]['weight_kg'], 72)

    def test_indivisible_thousand_record_platform_page_is_atomic(self):
        page = self.page([self.sample(str(index)) for index in range(1000)])
        self.assertEqual(self.send(page)['imported'], 1000)
        self.assertEqual(self.state()['pages'], 1)
        with self.assertRaises(ApiError):
            self.send(self.page([self.sample(str(index)) for index in range(1001)],
                                self.cursor(run_id=None, changes_token='too-large'), True))
        self.assertEqual(self.state()['pages'], 1)

    def test_profile_erasure_cascades_sync_inventory_and_receipts(self):
        self.send(self.page([self.sample()]))
        delete_data('profile', 'DELETE_PROFILE')
        with connect() as db:
            for table in ('device_body_sync_states', 'device_body_sync_seen', 'device_body_sync_receipts'):
                self.assertEqual(db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0], 0)
        with self.assertRaises(ApiError): self.state()

    def test_genuine_pre_sync_database_upgrade_preserves_body_history_and_seeds_slots(self):
        folder = Path(self.temp.name)
        migrations = folder / 'old-migrations'; migrations.mkdir()
        for migration in database.MIGRATIONS.glob('*.sql'):
            if migration.name < '042': shutil.copyfile(migration, migrations / migration.name)
        with patch.dict(os.environ, {'NUTRIPULSE_DB': str(folder / 'upgrade.sqlite3')}):
            with patch.object(database, 'MIGRATIONS', migrations):
                migrate(); seed()
                connection = device.connect_device({'provider': 'manual_device_import'})['id']
                with connect() as db:
                    sample_id = new_id()
                    db.execute('''INSERT INTO device_samples(id,connection_id,external_id,sample_type,start_at,local_date,value,unit)
                        VALUES (?,?,'hc-weight-one','body_weight','2020-01-01T00:00:00Z','2020-01-01',70,'kg')''', (sample_id, connection))
                    db.execute('''INSERT INTO body_measurements(id,user_id,measured_at,weight_kg,source_type,device_sample_id)
                        VALUES (?,'local-user','2020-01-01T00:00:00Z',70,'device',?)''', (new_id(), sample_id))
                    db.execute("UPDATE device_connections SET provider='health_connect' WHERE id=?", (connection,))
                    prior = [dict(row) for row in db.execute('SELECT * FROM body_measurements')]
            migrate()
            self.assertEqual(len(body_sync.context(connection)['items']), 2)
            self.assertTrue(all(row['cursor'] is None for row in body_sync.context(connection)['items']))
            with connect() as db:
                self.assertEqual([dict(row) for row in db.execute('SELECT * FROM body_measurements')], prior)
                self.assertEqual(db.execute('SELECT COUNT(*) FROM current_body_measurements').fetchone()[0], 1)

    def test_partial_snapshot_must_advance_without_changing_window_or_change_origin(self):
        cursor = self.cursor(phase='SNAPSHOT', page_token='page-two')
        self.send(self.page([self.sample()], cursor))
        for invalid in (cursor, cursor | {'page_token': 'three', 'changes_token': 'other'},
                        cursor | {'page_token': 'three', 'end_at': '2022-01-01T00:00:00Z'}):
            with self.subTest(cursor=invalid), self.assertRaises(ApiError): self.send(self.page([], invalid))
        self.assertEqual(self.state()['cursor'], cursor)

    def test_unseen_fat_appends_a_current_projection_without_erasing_prior_fat(self):
        self.send(self.page([self.sample()]))
        self.finish()
        self.send(self.page([self.sample('fat', kind='body_fat', value=20)], kind='body_fat'))
        self.finish('body_fat')
        body_sync.reset(self.connection, {'record_type': 'body_fat', 'version': self.state('body_fat')['version']}, new_id())
        self.send(self.page([], kind='body_fat'))
        self.assertEqual(self.finish('body_fat')['unseen'], 1)
        with connect() as db:
            self.assertIsNone(db.execute('SELECT body_fat_pct FROM current_body_measurements').fetchone()[0])
            self.assertEqual(db.execute('SELECT COUNT(*) FROM body_measurements WHERE body_fat_pct=20').fetchone()[0], 1)
        cursor = self.state('body_fat')['cursor'] | {'changes_token': 'fat-restored'}
        self.send(self.page([self.sample('fat', kind='body_fat', value=20)], cursor, True, 'body_fat'))
        with connect() as db:
            self.assertEqual(db.execute('SELECT body_fat_pct FROM current_body_measurements').fetchone()[0], 20)
