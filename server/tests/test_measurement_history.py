import os
import shutil
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from app.application.profile import service
from app.application.profile.privacy import delete_data, export_data
from app.infrastructure.db import database
from app.infrastructure.db.database import connect, migrate
from app.infrastructure.db.seed import seed
from app.shared.errors import ApiError
from tests.profile_fixture import confirm_nutrition_scope, save_measurement


class MeasurementHistoryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'measurements.sqlite3')})
        self.environment.start()
        migrate()
        seed()

    def tearDown(self):
        self.environment.stop()
        self.temp.cleanup()

    def body(self, **changes):
        return {'version': service.list_measurements()['version'], 'weight_kg': 70} | changes

    def test_valid_times_are_normalized_and_history_uses_actual_chronology(self):
        service.add_measurement(self.body(measured_at='2020-01-02T01:00:00+14:00', waist_cm=80.25))
        current = service.add_measurement(self.body(weight_kg=71, measured_at='2020-01-01T23:00:00-10:00', body_fat_pct=20))
        self.assertEqual(current['measurement']['weight_kg'], 71)
        backfilled = service.add_measurement(self.body(weight_kg=69, measured_at='2020-01-01T00:00:00Z'))
        self.assertEqual(backfilled['measurement']['weight_kg'], 71)
        rows = service.list_measurements()['items']
        self.assertEqual([row['weight_kg'] for row in rows], [71, 70, 69])
        self.assertEqual(rows[1]['measured_at'], '2020-01-01T11:00:00+00:00')
        self.assertEqual(rows[1]['waist_cm'], 80.25)
        self.assertEqual(rows[1]['source_type'], 'manual')
        self.assertNotIn('input_hash', rows[1])

    def test_invalid_numbers_times_and_future_dates_never_write(self):
        future = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        for change in ({'weight_kg': True}, {'weight_kg': '70'}, {'body_fat_pct': False}, {'waist_cm': '80'},
                       {'waist_cm': 0}, {'waist_cm': 301}, {'measured_at': None}, {'measured_at': ''},
                       {'measured_at': '2020-01-01'}, {'measured_at': '2020-01-01T12:00:00'},
                       {'measured_at': '2020-13-01T00:00:00Z'}, {'measured_at': future}, {'measured_at': 123}):
            with self.subTest(change=change), self.assertRaises(ApiError):
                service.add_measurement(self.body(**change))
        self.assertEqual(service.list_measurements()['total'], 0)

    def test_request_retries_are_idempotent_and_different_content_is_rejected(self):
        body = self.body(waist_cm=81)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: service.add_measurement(body, 'same-measurement'), range(2)))
        self.assertEqual(results[0]['measurement']['id'], results[1]['measurement']['id'])
        self.assertEqual(service.list_measurements()['total'], 1)
        with self.assertRaises(ApiError) as conflict:
            service.add_measurement(body | {'waist_cm': 82}, 'same-measurement')
        self.assertEqual(conflict.exception.status, 409)
        self.assertEqual(service.get_profile()['measurement']['waist_cm'], 81)

    def test_append_versions_survive_other_measurements_but_never_privacy_erasure(self):
        original = self.body()
        service.add_measurement(original)
        save_measurement(original | {'weight_kg': 71})
        self.assertEqual(service.list_measurements()['total'], 2)
        delete_data('profile', 'DELETE_PROFILE')
        with self.assertRaises(ApiError) as stale:
            service.add_measurement(original, 'old-pending-request')
        self.assertEqual(stale.exception.status, 409)
        self.assertEqual(service.list_measurements()['total'], 0)
        self.assertNotEqual(service.list_measurements()['version'], original['version'])
        with self.assertRaises(ApiError):
            service.add_measurement({'weight_kg': 70})

    def test_historical_backfill_keeps_latest_target_and_measurement_snapshots(self):
        confirm_nutrition_scope('1998-01-01')
        service.update_profile({'version': service.get_profile()['profile']['version'], 'formula_sex': 'male', 'height_cm': 175})
        service.add_measurement(self.body())
        preview = service.preview_goal({'goal_type': 'maintenance'})
        original = service.set_goal({'goal_type': 'maintenance', 'preview_fingerprint': preview['input_fingerprint']})
        backfilled = service.add_measurement(self.body(weight_kg=65, measured_at='2020-01-01T00:00:00Z'))
        self.assertEqual(backfilled['target']['id'], original['target']['id'])
        self.assertEqual(backfilled['measurement']['id'], original['measurement']['id'])
        save_measurement(self.body(weight_kg=72))
        self.assertNotEqual(service.get_profile()['target']['id'], original['target']['id'])
        self.assertEqual(export_data('profile')['tables']['body_measurements'][0]['weight_kg'], 65)

    def test_pagination_and_export_keep_optional_waist_and_source(self):
        service.add_measurement(self.body(waist_cm=82.5, body_fat_pct=20.5))
        save_measurement(self.body(weight_kg=71))
        first = service.list_measurements('1')
        last = service.list_measurements(1, first['next_cursor'])
        self.assertEqual((first['total'], first['limit']), (2, 1))
        self.assertEqual(first['version'], last['version'])
        self.assertEqual(first['history_version'], last['history_version'])
        self.assertIsNone(last['next_cursor'])
        self.assertNotEqual(first['items'][0]['id'], last['items'][0]['id'])
        self.assertEqual(last['items'][0]['waist_cm'], 82.5)
        for limit, cursor in ((True, None), ('x', None), (1.5, None), (0, None), (101, None), (1, -1), (1, '2.0')):
            with self.assertRaises(ApiError):
                service.list_measurements(limit, cursor)

    def test_upgrade_keeps_old_measurements_without_inventing_request_metadata(self):
        legacy = Path(self.temp.name) / 'old-migrations'
        legacy.mkdir()
        for migration in database.MIGRATIONS.glob('*.sql'):
            if migration.name < '027':
                shutil.copyfile(migration, legacy / migration.name)
        with patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'old.sqlite3')}):
            with patch.object(database, 'MIGRATIONS', legacy):
                migrate()
                # Populate the legacy schema directly below; do not run a newer catalogue seeder.
                with connect() as db:
                    db.execute('''INSERT INTO body_measurements(id,user_id,measured_at,weight_kg,waist_cm,source_type)
                        VALUES ('old','local-user','2020-01-01T08:00:00+08:00',70,80,'manual')''')
            migrate()
            row = service.get_profile()['measurement']
            self.assertEqual((row['measured_at'], row['waist_cm']), ('2020-01-01T08:00:00+08:00', 80))
            self.assertIsNone(row['input_hash'])
            self.assertIsNone(row['idempotency_key'])
