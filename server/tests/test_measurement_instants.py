import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from app.application.analytics.service import body_composition_series
from app.application.fitness import service as fitness
from app.application.fitness.device import connect_device, import_samples
from app.application.profile import service
from app.application.profile.privacy import export_data
from app.infrastructure.db.database import connect, migrate
from app.infrastructure.db.seed import seed
from app.infrastructure.db.backup import create_backup, verify_backup
from app.shared.errors import ApiError
from app.shared.measurement_time import measurement_time_key, normalized_measurement_time
from tests.profile_fixture import save_measurement, confirm_nutrition_scope
from tests.measurement_legacy_fixture import legacy_measurements


class ExactMeasurementTimeTest(unittest.TestCase):
    def test_normalization_retains_nanoseconds_and_exact_offset_equivalence(self):
        a = '2020-01-01T08:00:00.123456789+08:00'
        b = '2020-01-01T00:00:00.123456789Z'
        self.assertEqual(measurement_time_key(a), measurement_time_key(b))
        self.assertEqual(normalized_measurement_time(a), '2020-01-01T00:00:00.123456789+00:00')
        self.assertLess(measurement_time_key('2020-01-01T00:00:00.000000001Z'),
                        measurement_time_key('2020-01-01T00:00:00.000000002Z'))
        for value in ('0001-01-01T00:00:00.000000001Z', '1969-12-31T23:59:59.999999999Z',
                      '9999-12-31T23:59:59.999999999Z'):
            self.assertEqual(len(measurement_time_key(value)), 21)
            self.assertEqual(measurement_time_key(value), measurement_time_key(normalized_measurement_time(value)))

    def test_unknown_clocks_are_not_assigned_a_timezone_or_silently_rounded(self):
        for value in (None, True, 123, '', '2020-01-01', '2020-01-01T00:00:00',
                      '2020-02-31T00:00:00Z', '2020-01-01T00:00:00.1234567891Z'):
            with self.subTest(value=value):
                self.assertIsNone(measurement_time_key(value))


class MeasurementInstantTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'instants.sqlite3')})
        self.environment.start()
        migrate()
        seed()

    def tearDown(self):
        self.environment.stop()
        self.temp.cleanup()

    def body(self, **values):
        return {'version': service.get_profile()['measurements_version'], 'weight_kg': 70,
                'measured_at': '2020-01-01T00:00:00.000000001Z'} | values

    def test_equivalent_manual_time_is_rejected_before_preview_or_write(self):
        original = self.body()
        service.add_measurement(original, 'first')
        before = export_data('profile')['tables']
        duplicate = original | {'measured_at': '2020-01-01T08:00:00.000000001+08:00', 'waist_cm': 90}
        for callback in (lambda: service.preview_measurement(duplicate), lambda: service.add_measurement(duplicate, 'new-key')):
            with self.assertRaises(ApiError) as caught:
                callback()
            self.assertEqual((caught.exception.code, caught.exception.status), ('MEASUREMENT_TIME_CONFLICT', 409))
        self.assertEqual(export_data('profile')['tables'], before)
        service.add_measurement(original, 'first')
        self.assertEqual(service.list_measurements()['total'], 1)

    def test_concurrent_new_keys_for_one_instant_create_one_record(self):
        body = self.body()
        def save(key):
            try:
                service.add_measurement(body, key)
                return 'saved'
            except ApiError as error:
                return error.code
        with ThreadPoolExecutor(max_workers=4) as pool:
            result = list(pool.map(save, ['a', 'b', 'c', 'd']))
        self.assertEqual(result.count('saved'), 1)
        self.assertEqual(result.count('MEASUREMENT_TIME_CONFLICT'), 3)
        self.assertEqual(service.list_measurements()['total'], 1)

    def test_actual_clock_is_kept_without_an_automatic_offset_to_avoid_duplicates(self):
        class CapturedTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2020, 1, 1, 0, 0, 0, 123456, tzinfo=timezone.utc)
        body = self.body()
        body.pop('measured_at')
        with patch.object(service, 'datetime', CapturedTime):
            service.add_measurement(body, 'first')
            with self.assertRaises(ApiError) as caught:
                service.add_measurement(body, 'second')
        self.assertEqual(caught.exception.code, 'MEASUREMENT_TIME_CONFLICT')
        self.assertEqual(service.get_profile()['measurement']['measured_at'], '2020-01-01T00:00:00.123456+00:00')

    def test_profile_met_history_and_chart_share_the_true_latest_instant(self):
        later = save_measurement(self.body(measured_at='2020-01-01T00:00:00.000000002Z'))['measurement']['id']
        save_measurement(self.body(weight_kg=80))
        self.assertEqual(service.get_profile()['measurement']['id'], later)
        self.assertEqual(fitness.estimate_workout({'workout_type': 'walking', 'minutes': 10})['weight_kg'], 70)
        first = service.list_measurements(1)
        last = service.list_measurements(1, first['next_cursor'])
        self.assertEqual((first['items'][0]['weight_kg'], last['items'][0]['weight_kg']), (70, 80))
        chart = body_composition_series('2020-01-01', '2020-01-01')['series']
        self.assertEqual(chart[0]['weight_kg'], 70)

    def test_weekly_chart_orders_real_instants_instead_of_timezone_strings(self):
        save_measurement(self.body(measured_at='2020-01-01T23:00:00-10:00'))
        save_measurement(self.body(weight_kg=80, measured_at='2020-01-02T13:00:00+08:00'))
        self.assertEqual(body_composition_series('2020-01-02', '2020-01-02')['series'][0]['weight_kg'], 70)

    def test_review_distinguishes_a_nanosecond_beyond_the_seven_day_window(self):
        service.add_measurement(self.body(measured_at='2020-01-01T00:00:00Z'))
        inside = service.preview_measurement(self.body(weight_kg=100, measured_at='2020-01-08T00:00:00Z'))
        outside = service.preview_measurement(self.body(weight_kg=100, measured_at='2020-01-08T00:00:00.000000001Z'))
        self.assertTrue(inside['review']['requires_review'])
        self.assertFalse(outside['review']['requires_review'])

    def test_legacy_duplicates_are_preserved_and_sql_rejects_new_same_time_rows(self):
        with legacy_measurements([{'id': 'a', 'measured_at': '2020-01-01T00:00:00Z'},
                                  {'id': 'b', 'measured_at': '2020-01-01T08:00:00+08:00'},
                                  {'id': 'unknown', 'measured_at': 'time not recorded'}]):
            rows = service.list_measurements()['items']
            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[-1]['time_status'], 'unknown')
            self.assertEqual({row['measured_at'] for row in rows},
                             {'2020-01-01T00:00:00Z', '2020-01-01T08:00:00+08:00', 'time not recorded'})
            with self.assertRaises(sqlite3.IntegrityError):
                with connect() as db:
                    db.execute("INSERT INTO body_measurements(id,user_id,measured_at,weight_kg) VALUES ('new','local-user','2020-01-01T00:00:00Z',70)")
            self.assertEqual(service.list_measurements()['total'], 3)

    def test_unknown_legacy_clocks_remain_visible_without_automatic_estimates(self):
        with legacy_measurements([{'id': 'unknown', 'measured_at': '2020-01-01T00:00:00'}]):
            self.assertEqual(service.get_profile()['measurement_time_status'], 'unknown')
            self.assertEqual(service.list_measurements()['items'][0]['time_status'], 'unknown')
            with self.assertRaises(ApiError):
                fitness.estimate_workout({'workout_type': 'walking', 'minutes': 10})
            confirm_nutrition_scope('1998-01-01')
            service.update_profile({'version': service.get_profile()['profile']['version'], 'height_cm': 175, 'formula_sex': 'male'})
            self.assertIsNone(service.preview_goal({'goal_type': 'maintenance'})['proposed_target'])

    def test_invalid_device_clock_rolls_back_entire_sample_batch(self):
        connection = connect_device({'provider': 'health_connect'})
        with self.assertRaises(ApiError):
            import_samples(connection['id'], {'samples': [
                {'external_id': 'valid', 'sample_type': 'body_weight', 'local_date': '2020-01-01', 'value': 70,
                 'start_at': '2020-01-01T00:00:00Z'},
                {'external_id': 'invalid', 'sample_type': 'body_weight', 'local_date': '2020-01-01', 'value': 70,
                 'start_at': '2020-01-01T00:00:00'}]})
        with connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM device_samples').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM body_measurements').fetchone()[0], 0)

    def test_new_device_measurement_cannot_use_import_time_as_its_measurement_clock(self):
        connection = connect_device({'provider': 'health_connect'})
        with self.assertRaises(ApiError) as caught:
            import_samples(connection['id'], {'samples': [{'external_id': 'missing-clock',
                'sample_type': 'body_weight', 'local_date': '2020-01-01', 'value': 70}]})
        self.assertIn('实际测量时刻', caught.exception.message)
        self.assertEqual(service.list_measurements()['total'], 0)

    def test_materialized_keys_and_backup_verification_do_not_need_functions_to_read(self):
        service.add_measurement(self.body())
        backup = create_backup()
        self.assertIn('038_measurement_instants', verify_backup(backup)['schema_versions'])
        with closing(sqlite3.connect(backup)) as db:
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
            self.assertEqual(db.execute('SELECT measured_at_key FROM body_measurements').fetchone()[0],
                             measurement_time_key(self.body()['measured_at']))
