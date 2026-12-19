import json
import os
import shutil
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from app.application.analytics.service import day_summary
from app.application.fitness import device
from app.application.profile import calibration, data_policy, metabolism, provenance, service
from app.application.profile.privacy import delete_data, export_data
from app.infrastructure.db import database
from app.infrastructure.db.database import connect, migrate
from app.infrastructure.db.seed import seed
from app.shared.errors import ApiError
from app.shared.util import today
from tests.profile_fixture import confirm_nutrition_scope, save_preferences


class FieldProvenanceTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'fields.sqlite3')})
        self.environment.start()
        migrate()
        seed()
        # The bootstrap rows in migration 001 predate field auditing. Recreate
        # this synthetic account to exercise tracked initial inserts as well.
        delete_data('all', 'DELETE_ALL')
        confirm_nutrition_scope('1998-01-01')
        self.configure(bmr_method='manual', manual_bmr_kcal=1600, activity_factor_override=1.5)
        proposal = service.preview_goal({'goal_type': 'maintenance'})
        service.set_goal({'goal_type': 'maintenance', 'preview_fingerprint': proposal['input_fingerprint']})

    def tearDown(self):
        self.environment.stop()
        self.temp.cleanup()

    def configure(self, **changes):
        settings = service.get_profile()['metabolism']
        body = {key: settings[key] for key in ('version', 'bmr_method', 'manual_bmr_kcal',
                                              'activity_factor_override', 'locked_fields', 'target_eligibility')}
        body.update(changes)
        proposal = metabolism.preview(body)
        return metabolism.update(body | {'preview_fingerprint': proposal['input_fingerprint']})

    def field(self, key, state=None):
        return next(row for row in (state or provenance.current())['items'] if row['field'] == key)

    def review_body(self, key, action='review'):
        state = provenance.current()
        return {'version': state['version'], 'field': key,
                'field_version': self.field(key, state)['metadata']['version'], 'action': action}

    def seed_window(self):
        self.start = date.fromisoformat(today()) - timedelta(days=14)
        for index in range(14):
            day = (self.start + timedelta(days=index)).isoformat()
            fat, weight = 15 - index * .04, 70 - index * .04
            service.add_measurement({'version': service.get_profile()['measurements_version'],
                'weight_kg': weight, 'body_fat_pct': fat / weight * 100, 'measured_at': day + 'T12:00:00+08:00'})
            from app.application.nutrition.service import create_meal
            create_meal({'local_date': day, 'meal_type': 'lunch', 'status': 'CONSUMED',
                'items': [{'display_name': '合成全日实吃', 'amount': 1, 'unit': '份', 'kcal': 2000}]})
        return (self.start + timedelta(days=13)).isoformat()

    def calibration_body(self):
        return {'version': service.get_profile()['profile']['version'], 'action': 'calibrate', 'days': 14,
                'intake_complete': True, 'measurements_reviewed': True}

    def test_all_registered_values_have_stable_metadata_without_read_side_effects(self):
        before = service.get_profile()
        with connect() as db:
            count = db.execute('SELECT COUNT(*) FROM profile_field_events').fetchone()[0]
        fields = provenance.current()
        self.assertEqual(len(fields['items']), 64)
        for field in fields['items']:
            self.assertTrue({'value', 'field', 'label', 'group', 'metadata', 'can_review'} <= field.keys())
            self.assertTrue({'source', 'effective_at', 'updated_at', 'verification', 'version', 'reviewed_at'} <= field['metadata'].keys())
            self.assertRegex(field['metadata']['version'], r'^[0-9a-f]{64}$')
        self.assertEqual(provenance.current(), fields)
        self.assertEqual(service.get_profile(), before)
        self.assertEqual(self.field('profile.activity_level', fields)['metadata']['source'], 'initial_state')
        self.assertEqual(self.field('profile.birth_date', fields)['metadata']['source'], 'manual')
        self.assertEqual(self.field('measurement.weight_kg', fields)['metadata']['source'], 'not_recorded')
        with connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM profile_field_events').fetchone()[0], count)

    def test_review_changes_only_annotations_and_preserves_calculation_evidence(self):
        old = self.field('metabolism.manual_bmr_kcal')
        before = service.get_profile()
        with connect() as db:
            snapshot = db.execute('SELECT input_snapshot_json FROM nutrition_targets WHERE id=?', (before['target']['id'],)).fetchone()[0]
        reviewed = provenance.review(self.review_body('metabolism.manual_bmr_kcal'))
        field = self.field('metabolism.manual_bmr_kcal', reviewed)
        self.assertEqual(field['value'], 1600)
        self.assertEqual(field['metadata']['verification'], 'user_reviewed')
        self.assertEqual(field['metadata']['source'], old['metadata']['source'])
        self.assertEqual(field['metadata']['effective_at'], old['metadata']['effective_at'])
        self.assertNotEqual(field['metadata']['version'], old['metadata']['version'])
        self.assertEqual(service.get_profile()['target']['id'], before['target']['id'])
        recorded = next(row for row in reviewed['calculation']['fields'] if row['field'] == 'manual_bmr_kcal')
        self.assertEqual(recorded['metadata']['version'], old['metadata']['version'])
        self.assertEqual(recorded['metadata']['verification'], 'unverified')
        with connect() as db:
            self.assertEqual(db.execute('SELECT input_snapshot_json FROM nutrition_targets WHERE id=?', (before['target']['id'],)).fetchone()[0], snapshot)
        self.assertNotIn('field_provenance', service.get_profile()['target']['inputs'])

    def test_review_invalidates_unconfirmed_previews_and_late_model_context(self):
        state = service.get_profile()
        body = {'goal_type': 'muscle_gain'}
        goal = service.preview_goal(body)
        provenance.review(self.review_body('metabolism.manual_bmr_kcal'))
        with self.assertRaises(ApiError) as conflict:
            service.set_goal(body | {'preview_fingerprint': goal['input_fingerprint']})
        self.assertEqual(conflict.exception.status, 409)
        with connect() as db, self.assertRaises(ApiError) as model:
            service.check_profile_context(db, state)
        self.assertEqual(model.exception.status, 409)

    def test_changed_value_resets_its_review_without_rewriting_old_history(self):
        provenance.review(self.review_body('metabolism.manual_bmr_kcal'))
        reviewed = self.field('metabolism.manual_bmr_kcal')
        changed = self.configure(manual_bmr_kcal=1650.25)
        current = self.field('metabolism.manual_bmr_kcal')
        self.assertEqual(current['value'], 1650.25)
        self.assertEqual(current['metadata']['verification'], 'unverified')
        self.assertIsNone(current['metadata']['reviewed_at'])
        history = provenance.history('metabolism.manual_bmr_kcal')
        self.assertTrue(any(row['value'] == 1600 and row['metadata']['version'] == reviewed['metadata']['version'] for row in history['items']))
        evidence = next(row for row in provenance.current()['calculation']['fields'] if row['field'] == 'manual_bmr_kcal')
        self.assertEqual(evidence['metadata']['version'], current['metadata']['version'])
        self.assertFalse(any(row['metadata']['source'].startswith('proposed') for row in provenance.current()['calculation']['fields']))
        self.assertEqual(changed['metabolism']['manual_bmr_kcal'], 1650.25)

    def test_parallel_reviews_and_stale_owner_versions_cannot_both_commit(self):
        body = self.review_body('profile.birth_date')
        def review(_):
            try:
                return provenance.review(body)
            except ApiError as error:
                return error.status
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(review, range(2)))
        self.assertEqual(results.count(409), 1)
        old = self.review_body('measurement.weight_kg')
        service.add_measurement({'version': service.get_profile()['measurements_version'], 'weight_kg': 70})
        with self.assertRaises(ApiError) as changed:
            provenance.review(old)
        self.assertEqual(changed.exception.status, 409)

    def test_unreview_and_boundary_checks_cannot_modify_values_or_review_outputs(self):
        body = self.review_body('profile.birth_date')
        for change in ({'value': '2000-01-01'}, {'field': []}, {'field_version': 1}, {'action': 'verify_medically'}):
            with self.subTest(change=change), self.assertRaises(ApiError):
                provenance.review(body | change)
        for field in ('target.kcal', 'measurement.weight_kg', 'privacy.agent_sharing_enabled'):
            with self.assertRaises(ApiError):
                provenance.review(self.review_body(field))
        provenance.review(body)
        provenance.review(self.review_body('profile.birth_date', 'unreview'))
        self.assertEqual(self.field('profile.birth_date')['metadata']['verification'], 'unverified')
        self.assertEqual(service.get_profile()['profile']['birth_date'], '1998-01-01')

    def test_initial_history_has_real_values_and_pagination_preserves_field_versions(self):
        initial = self.field('profile.activity_level')
        service.update_profile({'version': service.get_profile()['profile']['version'], 'activity_level': 'high'})
        history = provenance.history('profile.activity_level', '1', '0')
        self.assertEqual(history['total'], 2)
        self.assertEqual(history['items'][0]['value'], 'high')
        older = provenance.history('profile.activity_level', '1', '1')['items'][0]
        self.assertEqual(older['value'], 'light')
        self.assertEqual(older['metadata']['version'], initial['metadata']['version'])
        for bad in ('1.5', '0', '51', True):
            with self.assertRaises(ApiError):
                provenance.history('profile.activity_level', bad)

    def test_profile_erasure_removes_old_evidence_and_rejects_old_reviews_of_identical_defaults(self):
        body = self.review_body('training.level')
        with connect() as db:
            old_ids = {row[0] for row in db.execute("SELECT id FROM profile_field_events WHERE field_key NOT LIKE 'privacy.%' AND field_key!='__privacy_initial'")}
        delete_data('profile', 'DELETE_PROFILE')
        with self.assertRaises(ApiError) as stale:
            provenance.review(body)
        self.assertEqual(stale.exception.status, 409)
        self.assertIsNone(self.field('profile.birth_date')['value'])
        exported = export_data('profile')['tables']['profile_field_events']
        self.assertFalse(old_ids & {row['id'] for row in exported})
        self.assertNotIn('1998-01-01', json.dumps(exported))
        with connect() as db:
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_history_and_field_annotations_roll_back_with_a_failed_target_write(self):
        before = provenance.current()
        with patch('app.application.profile.service._persist_target', side_effect=RuntimeError('disk failure')):
            with self.assertRaises(RuntimeError):
                service.update_profile({'version': service.get_profile()['profile']['version'], 'height_cm': 176})
        self.assertEqual(provenance.current(), before)

    def test_new_owner_measurement_metadata_tracks_the_actual_backfill_without_replacing_current(self):
        first = service.add_measurement({'version': service.get_profile()['measurements_version'], 'weight_kg': 70})
        current = self.field('measurement.weight_kg')
        service.add_measurement({'version': first['measurements_version'], 'weight_kg': 65,
                                'measured_at': '2020-01-01T08:00:00+08:00'})
        self.assertEqual(self.field('measurement.weight_kg'), current)
        historical = provenance.history('measurement.weight_kg')['items'][0]
        self.assertEqual(historical['value'], 65)
        self.assertEqual(historical['metadata']['effective_at'], '2020-01-01T00:00:00+00:00')

    def test_preference_training_and_privacy_writes_have_separate_field_provenance(self):
        state = service.get_profile()
        save_preferences({'version': state['preferences_version'], 'allergies': ['milk'],
            'restrictions': [], 'preferences': [{'category': 'cuisine', 'value_code': 'chinese_home', 'weight': .5}],
            'dining': {'max_cost_cny': 35, 'max_cook_minutes': 30, 'flavors': ['清淡'], 'flavor_weights': {'清淡': 1}, 'preferred_scenario': 'takeout'}})
        service.set_training_profile({'version': state['training']['version'], 'days_per_week': 5})
        policy = data_policy.get_settings()
        data_policy.update_settings({'version': policy['version'], 'agent_sharing_enabled': True,
                                     'chat_retention_days': 30, 'photo_retention_days': 7})
        for key in ('diet.allergies', 'diet.preferences', 'dining.max_cost_cny', 'training.days_per_week', 'privacy.agent_sharing_enabled'):
            self.assertEqual(self.field(key)['metadata']['source'], 'manual')
        self.assertEqual(self.field('training.level')['metadata']['source'], 'initial_state')

    def test_device_pairing_uses_independent_sample_times_and_review_does_not_make_them_paired(self):
        day = self.seed_window()
        connection = device.connect_device({'provider': 'health_connect'})
        weight, fat = 69.48, 14.48 / 69.48 * 100
        device.import_samples(connection['id'], {'samples': [
            {'external_id': 'weight', 'sample_type': 'body_weight', 'local_date': day, 'value': weight, 'start_at': day + 'T13:00:00+08:00'},
            {'external_id': 'fat', 'sample_type': 'body_fat', 'local_date': day, 'value': fat, 'start_at': day + 'T14:00:00+08:00'}]})
        field = self.field('measurement.body_fat_pct')
        self.assertEqual(field['metadata']['effective_at'], day + 'T14:00:00+08:00')
        provenance.review(self.review_body('measurement.body_fat_pct'))
        body = self.calibration_body()
        preview = calibration.preview(body)
        self.assertEqual(len(preview['snapshot']['used_measurements']), 13)
        self.assertTrue(any('不同时刻' in row['reason'] for row in preview['snapshot']['unused_measurements']))
        profile_version = service.get_profile()['profile']['version']
        device.import_samples(connection['id'], {'samples': [
            {'external_id': 'weight', 'sample_type': 'body_weight', 'local_date': day, 'value': weight, 'start_at': day + 'T14:00:00+08:00'}]})
        self.assertEqual(service.get_profile()['profile']['version'], profile_version)
        self.assertEqual(service.get_profile()['measurement']['measured_at'], day + 'T14:00:00+08:00')
        with self.assertRaises(ApiError) as stale:
            calibration.apply(body | {'preview_fingerprint': preview['input_fingerprint']})
        self.assertEqual(stale.exception.status, 409)
        self.assertEqual(len(calibration.preview(self.calibration_body())['snapshot']['used_measurements']), 14)

    def test_source_sample_erasure_clears_even_unused_snapshot_evidence_and_its_reviews(self):
        day = self.seed_window()
        connection = device.connect_device({'provider': 'health_connect'})
        device.import_samples(connection['id'], {'samples': [
            {'external_id': 'weight', 'sample_type': 'body_weight', 'local_date': day, 'value': 69.48, 'start_at': day + 'T13:00:00+08:00'},
            {'external_id': 'fat', 'sample_type': 'body_fat', 'local_date': day, 'value': 14.48 / 69.48 * 100, 'start_at': day + 'T14:00:00+08:00'}]})
        provenance.review(self.review_body('measurement.body_fat_pct'))
        body = self.calibration_body()
        preview = calibration.preview(body)
        saved = calibration.apply(body | {'preview_fingerprint': preview['input_fingerprint']})
        with connect() as db:
            sample = db.execute("SELECT id FROM device_samples WHERE external_id='fat'").fetchone()[0]
            self.assertEqual(db.execute('SELECT COUNT(*) FROM metabolic_calibration_source_samples WHERE calibration_id=?',
                                       (saved['calibration']['id'],)).fetchone()[0], 2)
            db.execute('DELETE FROM device_samples WHERE id=?', (sample,))
        self.assertIsNone(service.get_profile()['measurement']['body_fat_pct'])
        self.assertIsNone(service.get_profile()['calibration'])
        self.assertFalse(day_summary(today())['has_target'])
        with connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM profile_field_events WHERE sample_id=?', (sample,)).fetchone()[0], 0)
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_device_import_rolls_back_samples_measurements_metadata_and_target_together(self):
        connection = device.connect_device({'provider': 'health_connect'})
        before = provenance.current()
        with patch('app.application.profile.service._refresh_target_if_ready', side_effect=RuntimeError('disk failure')):
            with self.assertRaises(RuntimeError):
                device.import_samples(connection['id'], {'samples': [
                    {'external_id': 'weight', 'sample_type': 'body_weight', 'local_date': today(), 'value': 70, 'start_at': today() + 'T12:00:00+08:00'}]})
        self.assertEqual(provenance.current(), before)
        with connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM device_samples').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM body_measurements').fetchone()[0], 0)

    def test_legacy_upgrade_does_not_invent_field_times_or_rewrite_target_snapshots(self):
        legacy = Path(self.temp.name) / 'old-migrations'
        legacy.mkdir()
        for migration in database.MIGRATIONS.glob('*.sql'):
            if migration.name < '031':
                shutil.copyfile(migration, legacy / migration.name)
        with patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'legacy.sqlite3')}):
            with patch.object(database, 'MIGRATIONS', legacy):
                migrate()
                # Populate the legacy schema directly below; do not run a newer catalogue seeder.
                with connect() as db:
                    db.execute("UPDATE profiles SET height_cm=180,updated_at='2020-01-01'")
            migrate()
            meta = self.field('profile.height_cm')['metadata']
            self.assertEqual(meta['source'], 'legacy_unknown')
            self.assertIsNone(meta['effective_at'])
            self.assertIsNone(meta['updated_at'])
            before = self.field('profile.height_cm')
            provenance.review(self.review_body('profile.height_cm'))
            reviewed = self.field('profile.height_cm')
            self.assertEqual(reviewed['value'], before['value'])
            self.assertEqual(reviewed['metadata']['source'], 'legacy_unknown')
            self.assertIsNone(reviewed['metadata']['effective_at'])
