import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from app.application.profile import service, provenance
from app.application.profile.privacy import delete_data, export_data
from app.infrastructure.db.database import connect, migrate
from app.infrastructure.db.seed import seed
from app.shared.errors import ApiError
from tests.measurement_legacy_fixture import legacy_measurements


class MeasurementReviewTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'review.sqlite3')})
        self.environment.start()
        migrate()
        seed()

    def tearDown(self):
        self.environment.stop()
        self.temp.cleanup()

    def insert(self, ident='base', measured_at='2020-01-01T00:00:00Z', weight=70, fat=20, waist=80, source='manual'):
        with connect() as db:
            db.execute('''INSERT INTO body_measurements(id,user_id,measured_at,weight_kg,body_fat_pct,waist_cm,source_type)
                VALUES (?,'local-user',?,?,?,?,?)''', (ident, measured_at, weight, fat, waist, source))

    def body(self, **changes):
        return {'version': service.list_measurements()['version'], 'measured_at': '2020-01-02T00:00:00Z',
                'weight_kg': 70, 'body_fat_pct': 20, 'waist_cm': 80} | changes

    def preview(self, **changes):
        return service.preview_measurement(self.body(**changes))

    def field(self, preview, name):
        return next(row for row in preview['review']['fields'] if row['field'] == name)

    def test_height_first_entry_and_exact_review_boundary_preserve_original_values(self):
        state = service.update_profile({'version': service.get_profile()['profile']['version'], 'height_cm': 170})
        self.assertEqual(state['height_review_rule']['difference_cm'], 5)
        body = {'version': state['profile']['version'], 'height_cm': 175.0}
        with self.assertRaises(ApiError) as failure:
            service.update_profile(body)
        self.assertEqual(failure.exception.code, 'MEASUREMENT_REVIEW_REQUIRED')
        saved = service.update_profile(body | {'height_reviewed': True})
        self.assertEqual(saved['profile']['height_cm'], 175.0)
        field = next(row for row in provenance.current()['items'] if row['field'] == 'profile.height_cm')
        self.assertEqual(field['metadata']['source'], 'manual')
        self.assertIsNone(field['metadata']['reviewed_at'])

    def test_height_confirmation_flag_is_strict_and_does_not_enter_profile_fields(self):
        version = service.get_profile()['profile']['version']
        for value in (1, 'yes', None, []):
            with self.subTest(value=value), self.assertRaises(ApiError):
                service.update_profile({'version': version, 'height_cm': 175, 'height_reviewed': value})
        self.assertIsNone(service.get_profile()['profile']['height_cm'])
        saved = service.update_profile({'version': version, 'height_cm': 175, 'height_reviewed': True})
        self.assertNotIn('height_reviewed', saved['profile'])

    def test_height_small_changes_and_unrelated_edits_do_not_require_confirmation(self):
        state = service.update_profile({'version': service.get_profile()['profile']['version'], 'height_cm': 170})
        changed = service.update_profile({'version': state['profile']['version'], 'height_cm': 174.99})
        renamed = service.update_profile({'version': changed['profile']['version'], 'display_name': '合成昵称'})
        self.assertEqual(renamed['profile']['height_cm'], 174.99)
        cleared = service.update_profile({'version': renamed['profile']['version'], 'height_cm': None})
        self.assertIsNone(cleared['profile']['height_cm'])

    def test_height_review_failure_keeps_all_profile_changes_atomic(self):
        state = service.update_profile({'version': service.get_profile()['profile']['version'], 'height_cm': 170})
        before = export_data('profile')['tables']
        with self.assertRaises(ApiError):
            service.update_profile({'version': state['profile']['version'], 'height_cm': 190,
                                    'display_name': '不能局部保存', 'height_reviewed': False})
        self.assertEqual(export_data('profile')['tables'], before)

    def test_height_parallel_confirmations_use_the_current_profile_version(self):
        state = service.update_profile({'version': service.get_profile()['profile']['version'], 'height_cm': 170})
        def save(height):
            try:
                return service.update_profile({'version': state['profile']['version'], 'height_cm': height,
                                               'height_reviewed': True})['profile']['height_cm']
            except ApiError as failure:
                return failure.code
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(save, [180, 165]))
        self.assertEqual(results.count('VERSION_CONFLICT'), 1)
        self.assertIn(service.get_profile()['profile']['height_cm'], (180, 165))

    def test_first_preview_is_read_only_and_does_not_call_missing_values_zero(self):
        before = export_data('profile')['tables']
        preview = self.preview(body_fat_pct=None, waist_cm=None)
        self.assertFalse(preview['review']['requires_review'])
        self.assertEqual(self.field(preview, 'weight_kg')['status'], 'no_comparable_neighbor')
        self.assertEqual(self.field(preview, 'body_fat_pct')['status'], 'not_recorded')
        self.assertEqual(export_data('profile')['tables'], before)

    def test_rule_boundary_and_seven_day_window_use_real_instants(self):
        self.insert(measured_at='2020-01-01T08:00:00+08:00')
        self.assertTrue(self.preview(weight_kg=73.5, measured_at='2020-01-08T00:00:00Z')['review']['requires_review'])
        self.assertFalse(self.preview(weight_kg=73.4999, measured_at='2020-01-08T00:00:00Z')['review']['requires_review'])
        self.assertFalse(self.preview(weight_kg=90, measured_at='2020-01-08T00:00:00.000001Z')['review']['requires_review'])
        self.insert(ident='later', weight=73.5, measured_at='2020-01-03T00:00:00Z')
        self.assertTrue(self.preview(weight_kg=70)['review']['requires_review'])

    def test_historical_backfill_compares_both_sides_and_nearest_field_values(self):
        self.insert(ident='older', measured_at='2020-01-01T00:00:00Z')
        self.insert(ident='newer', measured_at='2020-01-03T00:00:00Z', weight=71)
        self.insert(ident='missing-fat', measured_at='2020-01-02T12:00:00Z', weight=70, fat=None)
        preview = self.preview(weight_kg=90)
        comparisons = self.field(preview, 'weight_kg')['comparisons']
        self.assertEqual({row['measurement_id'] for row in comparisons}, {'older', 'missing-fat'})
        self.assertTrue(all(row['requires_review'] for row in comparisons))
        self.assertEqual({row['measurement_id'] for row in self.field(preview, 'body_fat_pct')['comparisons']}, {'older', 'newer'})

    def test_same_time_conflict_cannot_be_hidden_by_equal_duplicate(self):
        with legacy_measurements([{'id': 'different', 'measured_at': '2020-01-02T00:00:00Z', 'weight_kg': 71},
                                  {'id': 'equal', 'measured_at': '2020-01-02T00:00:00Z'}]):
            row = next(row for row in service.list_measurements()['items'] if row['id'] == 'equal')
            comparison = next(field for field in row['measurement_review']['fields'] if field['field'] == 'weight_kg')['comparisons'][0]
            self.assertEqual((comparison['measurement_id'], comparison['reason']), ('different', 'same_instant_conflict'))
            with self.assertRaises(ApiError) as failure:
                self.preview()
            self.assertEqual(failure.exception.code, 'MEASUREMENT_TIME_CONFLICT')

    def test_fat_uses_percentage_points_and_waist_uses_centimeters(self):
        self.insert(fat=0)
        preview = self.preview(body_fat_pct=5, waist_cm=85)
        fat = self.field(preview, 'body_fat_pct')['comparisons'][0]
        waist = self.field(preview, 'waist_cm')['comparisons'][0]
        self.assertTrue(fat['requires_review'] and waist['requires_review'])
        self.assertIsNone(fat['relative_pct'])
        self.assertEqual((fat['delta'], waist['delta']), (5, 5))

    def test_same_time_batch_keeps_a_conflicting_reference_for_both_extremes(self):
        with legacy_measurements([{'id': f'equal-{index}', 'measured_at': '2020-01-02T00:00:00Z'} for index in range(32)]):
            self.assertTrue(all(not row['measurement_review']['requires_review']
                                for row in service.list_measurements(100)['items']))
            self.insert(ident='extreme', measured_at='2020-01-02T00:00:00Z', weight=100, source='health_connect')
            rows = service.list_measurements(100)['items']
            self.assertTrue(all(row['measurement_review']['requires_review'] for row in rows))
            for row in rows:
                comparisons = row['measurement_review']['fields'][0]['comparisons']
                self.assertTrue(all(reference['measurement_id'] != row['id'] for reference in comparisons))

    def test_unknown_legacy_times_and_untracked_device_fat_are_explicitly_unknown(self):
        self.insert(ident='naive', measured_at='2020-01-01T00:00:00', weight=90)
        self.insert(ident='device', fat=50, source='health_connect')
        preview = self.preview()
        self.assertFalse(preview['review']['requires_review'])
        self.assertEqual(self.field(preview, 'body_fat_pct')['status'], 'no_comparable_neighbor')
        rows = {row['id']: row for row in service.list_measurements()['items']}
        self.assertTrue(all(field['status'] == 'time_unknown' for field in rows['naive']['measurement_review']['fields']))
        self.assertEqual(rows['device']['measurement_review']['fields'][1]['status'], 'time_unknown')

    def test_device_fat_uses_its_own_actual_measurement_time(self):
        self.insert(source='health_connect', fat=50)
        with connect() as db:
            db.execute('''INSERT INTO profile_field_events(id,user_id,field_key,owner_id,group_name,label,
                value_json,source,source_ref,effective_at,verification,event_type,recorded_at,measurement_id)
                VALUES ('fat-event','local-user','measurement.body_fat_pct','base','身体测量','体脂率','50',
                'device','health_connect','2019-01-01T00:00:00Z','unverified','changed','2020-01-01T00:00:00Z','base')''')
        self.assertFalse(self.preview()['review']['requires_review'])
        with connect() as db:
            db.execute("UPDATE profile_field_events SET effective_at='2020-01-01T23:30:00-01:00' WHERE id='fat-event'")
        fat = self.field(self.preview(), 'body_fat_pct')['comparisons'][0]
        self.assertEqual(fat['direction'], 'after')
        self.assertTrue(fat['requires_review'])
        self.assertEqual(fat['source_ref'], 'health_connect')

    def test_flagged_values_require_explicit_review_and_are_saved_without_correction(self):
        self.insert()
        body = self.body(weight_kg=90, waist_cm=91.25)
        before = export_data('profile')['tables']
        with self.assertRaises(ApiError) as failure:
            service.add_measurement(body)
        self.assertEqual((failure.exception.status, failure.exception.code), (409, 'MEASUREMENT_REVIEW_REQUIRED'))
        self.assertEqual(export_data('profile')['tables'], before)
        preview = service.preview_measurement(body)
        state = service.add_measurement(body | {'review_fingerprint': preview['input_fingerprint']})
        self.assertEqual((state['measurement']['weight_kg'], state['measurement']['waist_cm']), (90, 91.25))
        self.assertTrue(state['measurement_review']['requires_review'])
        self.assertEqual(state['measurement']['source_type'], 'manual')

    def test_edited_input_or_new_comparison_invalidates_confirmation(self):
        self.insert()
        body = self.body(weight_kg=90)
        fingerprint = service.preview_measurement(body)['input_fingerprint']
        with self.assertRaises(ApiError) as edited:
            service.add_measurement(body | {'weight_kg': 89, 'review_fingerprint': fingerprint})
        self.assertEqual(edited.exception.code, 'VERSION_CONFLICT')
        self.insert(ident='intervening', measured_at='2020-01-01T12:00:00Z', weight=72)
        with self.assertRaises(ApiError):
            service.add_measurement(body | {'review_fingerprint': fingerprint})
        self.assertEqual(service.list_measurements()['total'], 2)

    def test_nonflagged_preview_is_also_fenced_against_a_new_outlier_reference(self):
        self.insert()
        body = self.body()
        fingerprint = service.preview_measurement(body)['input_fingerprint']
        self.insert(ident='intervening', measured_at='2020-01-01T12:00:00Z', weight=100)
        with self.assertRaises(ApiError) as failure:
            service.add_measurement(body | {'review_fingerprint': fingerprint})
        self.assertEqual(failure.exception.code, 'VERSION_CONFLICT')

    def test_parallel_confirmation_commits_once_and_original_retry_remains_idempotent(self):
        self.insert()
        body = self.body(weight_kg=90)
        body['review_fingerprint'] = service.preview_measurement(body)['input_fingerprint']
        def save(key):
            try:
                service.add_measurement(body, key)
                return key
            except ApiError as failure:
                return failure.code
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(save, ['first', 'second']))
        self.assertEqual(results.count('MEASUREMENT_TIME_CONFLICT'), 1)
        key = next(value for value in results if value != 'MEASUREMENT_TIME_CONFLICT')
        service.add_measurement(body, key)
        self.assertEqual(service.list_measurements()['total'], 2)
        with self.assertRaises(ApiError):
            service.add_measurement(body | {'weight_kg': 91}, key)

    def test_erasure_invalidates_preview_and_removes_dynamic_comparison_sources(self):
        self.insert()
        body = self.body(weight_kg=90)
        body['review_fingerprint'] = service.preview_measurement(body)['input_fingerprint']
        delete_data('profile', 'DELETE_PROFILE')
        with self.assertRaises(ApiError):
            service.add_measurement(body, 'erased-preview')
        current = service.get_profile()
        self.assertIsNone(current['measurement'])
        self.assertNotIn('measurement_review', current)
        self.assertEqual(service.list_measurements()['items'], [])

    def test_malformed_confirmation_is_rejected_without_writes(self):
        for fingerprint in (True, [], '', 'wrong', '0' * 63):
            with self.subTest(fingerprint=fingerprint), self.assertRaises(ApiError):
                service.add_measurement(self.body() | {'review_fingerprint': fingerprint})
        preview = self.preview()
        with self.assertRaises(ApiError):
            service.add_measurement({'version': preview['version'], 'weight_kg': 70,
                                     'review_fingerprint': preview['input_fingerprint']})
        self.assertEqual(service.list_measurements()['total'], 0)
