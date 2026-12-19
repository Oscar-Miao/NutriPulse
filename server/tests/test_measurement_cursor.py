import base64
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.application.profile import service
from app.application.profile.privacy import delete_data
from app.infrastructure.db import database
from app.infrastructure.db.database import connect, migrate
from app.infrastructure.db.seed import seed
from app.shared.errors import ApiError
from tests.measurement_legacy_fixture import legacy_measurements


class MeasurementCursorTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'cursor.sqlite3')})
        self.environment.start()
        # Preserved legacy records include ties and unknown clocks.
        rows = [{'id': ident, 'measured_at': stamp} for ident, stamp in [('a', '2020-01-01T00:00:00Z'), ('b', '2020-01-01T08:00:00+08:00'),
                                 ('c', '2020-01-01T23:00:00-10:00'), ('d', '2020-01-03T00:00:00Z'),
                                 ('e', 'unknown'), ('f', 'not-recorded'), ('g', '2020-01-02T00:00:00Z')]]
        self.legacy = legacy_measurements(rows)
        self.legacy.__enter__()

    def tearDown(self):
        self.legacy.__exit__(None, None, None)
        self.environment.stop()
        self.temp.cleanup()

    def assert_stale(self, cursor):
        with self.assertRaises(ApiError) as caught:
            service.list_measurements(2, cursor)
        self.assertEqual((caught.exception.status, caught.exception.code), (409, 'VERSION_CONFLICT'))

    def test_cursor_traverses_ties_timezones_and_unknown_clocks_without_gaps(self):
        expected = [row['id'] for row in service.list_measurements(100)['items']]
        first = service.list_measurements(2)
        page, ids = first, []
        while True:
            self.assertEqual((page['total'], page['history_version']), (7, first['history_version']))
            ids.extend(row['id'] for row in page['items'])
            if page['next_cursor'] is None:
                break
            page = service.list_measurements(2, page['next_cursor'])
        self.assertEqual(ids, expected)
        self.assertEqual(len(set(ids)), 7)
        self.assertEqual(set(ids[-2:]), {'e', 'f'})
        self.assertNotIn('offset', first)

    def test_append_invalidates_cursor_but_not_new_measurement_privacy_version(self):
        first = service.list_measurements(2)
        service.add_measurement({'version': first['version'], 'weight_kg': 70, 'measured_at': '2021-01-01T00:00:00Z'})
        self.assert_stale(first['next_cursor'])
        fresh = service.list_measurements(2)
        self.assertEqual(fresh['version'], first['version'])
        self.assertNotEqual(fresh['history_version'], first['history_version'])
        self.assertEqual(fresh['total'], 8)

    def test_backfill_mutation_and_source_deletion_each_invalidate_prior_snapshot(self):
        statements = ["INSERT INTO body_measurements(id,user_id,measured_at,weight_kg) VALUES ('backfill','local-user','2010-01-01T00:00:00Z',70)",
                      "INSERT INTO body_measurements(id,user_id,measured_at,weight_kg) VALUES ('new-reading','local-user','2011-01-01T00:00:00Z',71)",
                      "DELETE FROM body_measurements WHERE id='b'"]
        for sql in statements:
            with self.subTest(sql=sql):
                cursor = service.list_measurements(2)['next_cursor']
                with connect() as db:
                    db.execute(sql)
                self.assert_stale(cursor)

    def test_comparison_provenance_changes_invalidate_history_but_reading_does_not(self):
        first = service.list_measurements(2)
        self.assertEqual(service.list_measurements(2), first)
        from app.application.profile import provenance
        with connect() as db:
            provenance.record_measurement(db, 'a', None, 'manual')
        self.assert_stale(first['next_cursor'])

    def test_successful_idempotent_retry_does_not_invalidate_cursor(self):
        body = {'version': service.list_measurements()['version'], 'weight_kg': 70, 'measured_at': '2021-01-01T00:00:00Z'}
        service.add_measurement(body, 'same-measurement')
        first = service.list_measurements(2)
        service.add_measurement(body, 'same-measurement')
        self.assertEqual(service.list_measurements(2), first)
        self.assertTrue(service.list_measurements(2, first['next_cursor'])['items'])

    def test_all_data_erasure_and_new_user_counter_do_not_accept_old_cursor(self):
        first = service.list_measurements(2)
        delete_data('all', 'DELETE_ALL')
        self.assert_stale(first['next_cursor'])
        fresh = service.list_measurements(2)
        self.assertEqual(fresh['items'], [])
        self.assertIsNone(fresh['next_cursor'])

    def test_invalid_cursor_and_limit_are_boundary_errors(self):
        encode = lambda data: base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip('=')
        for cursor in ('', 'not.a.cursor', 'x', 'x' * 513, True, 1, encode([]),
                       encode({'version': '1:0', 'after': ''}), encode({'version': None, 'after': 'a'}),
                       encode({'version': service.list_measurements()['history_version'], 'after': 'missing'})):
            with self.subTest(cursor=cursor), self.assertRaises(ApiError) as caught:
                service.list_measurements(2, cursor)
            self.assertEqual(caught.exception.status, 400)
        with self.assertRaises(ApiError):
            service.list_measurements('9' * 5000)

    def test_upgrade_preserves_history_and_initializes_cursor_without_rewriting_times(self):
        old = Path(self.temp.name) / 'old-migrations'
        old.mkdir()
        for migration in database.MIGRATIONS.glob('*.sql'):
            if migration.name < '037':
                shutil.copyfile(migration, old / migration.name)
        with patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'old.sqlite3')}):
            with patch.object(database, 'MIGRATIONS', old):
                migrate()
                with connect() as db:
                    for ident in ('old-a', 'old-b'):
                        db.execute("INSERT INTO body_measurements(id,user_id,measured_at,weight_kg) VALUES (?,'local-user','unknown',70)", (ident,))
            migrate()
            first = service.list_measurements(1)
            last = service.list_measurements(1, first['next_cursor'])
            self.assertEqual({first['items'][0]['id'], last['items'][0]['id']}, {'old-a', 'old-b'})
            self.assertEqual(first['items'][0]['measured_at'], 'unknown')
