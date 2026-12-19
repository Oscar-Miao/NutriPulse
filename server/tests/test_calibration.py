import os
import shutil
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from app.application.analytics.service import day_summary, energy_series
from app.application.fitness.device import connect_device, import_samples, disconnect
from app.application.nutrition.service import create_meal, get_meal, update_meal
from app.application.profile import calibration, metabolism, service
from app.application.profile.privacy import delete_data, deletion_preview, export_data
from app.application.recommendation.service import recommend
from app.domain.calibration import observed_energy_balance
from app.infrastructure.db import database
from app.infrastructure.db.database import connect, migrate
from app.infrastructure.db.seed import seed
from app.shared.errors import ApiError
from app.shared.util import today
from tests.profile_fixture import confirm_nutrition_scope
from tests.device_fixture import source_origin


class CalibrationTest(unittest.TestCase):
    def test_revised_device_projection_is_used_once_without_old_revision_in_preview(self):
        self.seed_window()
        day = self.end.isoformat()
        connection = connect_device({'provider': 'health_connect'})['id']
        instant = day + 'T14:00:00+08:00'
        weight = {'external_id': 'revision-weight', 'sample_type': 'body_weight', 'local_date': day,
                  'start_at': instant, 'value': 69.48, 'source_metadata': source_origin(record='cal-weight') |
                  {'last_modified_at': day + 'T15:00:00+08:00'}}
        fat = {'external_id': 'revision-fat', 'sample_type': 'body_fat', 'local_date': day,
               'start_at': instant, 'value': 21, 'source_metadata': source_origin(record='cal-fat') |
               {'last_modified_at': day + 'T15:00:00+08:00'}}
        import_samples(connection, {'samples': [weight, fat]})
        old_id = service.get_profile()['measurement']['id']
        before = calibration.preview(self.body())['snapshot']
        self.assertIn(old_id, {row['id'] for row in before['used_measurements']})
        import_samples(connection, {'samples': [fat | {'value': 22, 'source_metadata': source_origin(2, record='cal-fat') |
                                                {'last_modified_at': day + 'T16:00:00+08:00'}}]})
        new_id = service.get_profile()['measurement']['id']
        after = calibration.preview(self.body())['snapshot']
        self.assertEqual(len(after['used_measurements']), 14)
        self.assertIn(new_id, {row['id'] for row in after['used_measurements']})
        self.assertNotIn(old_id, {row['id'] for row in after['used_measurements'] + after['unused_measurements']})
        self.assertNotEqual(new_id, old_id)

    def test_device_pairing_does_not_round_different_nanosecond_clocks_into_one(self):
        self.seed_window()
        day = self.end.isoformat()
        connection = connect_device({'provider': 'health_connect'})
        weight_time, fat_time = day + 'T14:00:00.000000001+08:00', day + 'T14:00:00.000000002+08:00'
        import_samples(connection['id'], {'samples': [
            {'external_id': 'nano-weight', 'sample_type': 'body_weight', 'local_date': day, 'value': 69.48, 'start_at': weight_time},
            {'external_id': 'nano-fat', 'sample_type': 'body_fat', 'local_date': day, 'value': 21, 'start_at': fat_time}]})
        unpaired = calibration.preview(self.body())['snapshot']
        self.assertEqual(len(unpaired['used_measurements']), 13)
        self.assertTrue(any('不同时刻' in row['reason'] for row in unpaired['unused_measurements']))
        import_samples(connection['id'], {'samples': [
            {'external_id': 'nano-fat', 'sample_type': 'body_fat', 'local_date': day, 'value': 21, 'start_at': weight_time}]})
        self.assertEqual(len(calibration.preview(self.body())['snapshot']['used_measurements']), 14)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'calibration.sqlite3')})
        self.environment.start()
        migrate()
        seed()
        confirm_nutrition_scope('1998-01-01')
        settings = service.get_profile()['metabolism']
        body = {key: settings[key] for key in ('version', 'bmr_method', 'manual_bmr_kcal',
                                              'activity_factor_override', 'locked_fields', 'target_eligibility')}
        body.update({'bmr_method': 'manual', 'manual_bmr_kcal': 1600})
        preview = metabolism.preview(body)
        metabolism.update(body | {'preview_fingerprint': preview['input_fingerprint']})
        goal = service.preview_goal({'goal_type': 'maintenance'})
        service.set_goal({'goal_type': 'maintenance', 'preview_fingerprint': goal['input_fingerprint']})

    def tearDown(self):
        self.environment.stop()
        self.temp.cleanup()

    def seed_window(self, days=14):
        profile = service.get_profile()
        zone = ZoneInfo(profile['profile']['timezone'])
        self.end = date.fromisoformat(today(zone.key)) - timedelta(days=1)
        self.start = self.end - timedelta(days=days - 1)
        self.meals, self.measurements = [], []
        for index in range(days):
            day = self.start + timedelta(days=index)
            fat_mass, lean_mass = 15 - index * 0.04, 55
            weight = fat_mass + lean_mass
            state = service.add_measurement({'version': service.get_profile()['measurements_version'],
                'weight_kg': weight, 'body_fat_pct': fat_mass / weight * 100,
                'measured_at': datetime.combine(day, time(12), zone).isoformat()})
            self.measurements.append(state['measurement']['id'])
            self.meals.append(create_meal({'local_date': day.isoformat(), 'meal_type': 'lunch', 'status': 'CONSUMED',
                'items': [{'display_name': '合成完整日摄入', 'amount': 1, 'unit': '份', 'kcal': 2000}]})['id'])

    def body(self, **changes):
        return {'version': service.get_profile()['profile']['version'], 'action': 'calibrate', 'days': 14,
                'intake_complete': True, 'measurements_reviewed': True} | changes

    def adopt(self):
        body = self.body()
        preview = calibration.preview(body)
        self.assertTrue(preview['can_apply'], preview['missing_fields'])
        return calibration.apply(body | {'preview_fingerprint': preview['input_fingerprint']})

    def test_balance_estimate_and_preview_are_read_only_and_preserve_data_provenance(self):
        self.seed_window()
        before = service.get_profile()
        preview = calibration.preview(self.body())
        self.assertEqual(service.get_profile(), before)
        self.assertTrue(preview['can_apply'], preview['missing_fields'])
        result = preview['snapshot']['result']
        self.assertEqual(result['tdee_kcal'], 2377.6)
        self.assertAlmostEqual(result['weight_kg_per_week'], -0.28)
        self.assertAlmostEqual(result['fat_mass_kg_per_week'], -0.28)
        self.assertEqual(result['paired_days'], 14)
        self.assertEqual(preview['snapshot']['period_start'], self.start.isoformat())
        self.assertEqual(preview['proposed_target']['bmr_kcal'], 1600)
        self.assertIn('observed-body-energy-v1', preview['proposed_target']['algorithm_version'])
        with connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM metabolic_calibrations').fetchone()[0], 0)

    def test_adoption_uses_fixed_observed_tdee_keeps_locks_and_retains_old_snapshots(self):
        self.seed_window()
        state = service.get_profile()
        settings = state['metabolism']
        config = {key: settings[key] for key in ('version', 'bmr_method', 'manual_bmr_kcal', 'activity_factor_override', 'locked_fields', 'target_eligibility')}
        config['locked_fields'] = {'kcal': 1800.5, 'protein_g': 110.25}
        proposed = metabolism.preview(config)
        original = metabolism.update(config | {'preview_fingerprint': proposed['input_fingerprint']})
        adopted = self.adopt()
        self.assertEqual(adopted['metabolism']['tdee_method'], 'trend')
        self.assertEqual(adopted['target']['calibration_id'], adopted['calibration']['id'])
        self.assertEqual(adopted['target']['inputs']['calibration_id'], adopted['calibration']['id'])
        self.assertEqual(adopted['target']['profile_version'], adopted['profile']['profile_version'])
        self.assertEqual(adopted['target']['kcal'], 1800.5)
        changed = service.add_measurement({'version': adopted['measurements_version'], 'weight_kg': 72})
        goal = service.preview_goal({'goal_type': 'muscle_gain'})
        changed = service.set_goal({'goal_type': 'muscle_gain', 'preview_fingerprint': goal['input_fingerprint']})
        self.assertEqual(changed['target']['tdee_kcal'], adopted['target']['tdee_kcal'])
        self.assertEqual(changed['target']['protein_g'], 110.25)
        self.assertEqual(changed['target']['kcal'], 1800.5)
        with connect() as db:
            self.assertEqual(db.execute('SELECT kcal FROM nutrition_targets WHERE id=?', (original['target']['id'],)).fetchone()[0], 1800.5)

    def test_missing_actual_days_are_unknown_and_plans_or_deleted_meals_cannot_fill_them(self):
        self.seed_window()
        with connect() as db:
            db.execute("UPDATE meals SET status='PLANNED' WHERE id=?", (self.meals[0],))
            db.execute("UPDATE meals SET deleted_at=CURRENT_TIMESTAMP WHERE id=?", (self.meals[1],))
        preview = calibration.preview(self.body())
        self.assertFalse(preview['can_apply'])
        self.assertIsNone(preview['snapshot']['result'])
        self.assertEqual(preview['snapshot']['missing_intake_dates'], [self.start.isoformat(), (self.start + timedelta(days=1)).isoformat()])
        self.assertIsNone(preview['snapshot']['daily_intake'][0]['kcal'])

    def test_coverage_and_both_explicit_review_flags_are_required(self):
        self.seed_window()
        for flags in ({'intake_complete': False}, {'measurements_reviewed': False}):
            preview = calibration.preview(self.body(**flags))
            self.assertFalse(preview['can_apply'])
            self.assertIsNotNone(preview['snapshot']['result'])
        with connect() as db:
            db.execute('UPDATE body_measurements SET body_fat_pct=NULL WHERE id IN (?,?,?,?,?,?,?,?)', tuple(self.measurements[:8]))
        preview = calibration.preview(self.body())
        self.assertFalse(preview['can_apply'])
        self.assertIsNone(preview['snapshot']['result'])
        self.assertEqual(len(preview['snapshot']['unused_measurements']), 8)

    def test_latest_daily_record_never_inherits_body_fat_from_an_older_measurement(self):
        self.seed_window()
        latest = service.add_measurement({'version': service.get_profile()['measurements_version'], 'weight_kg': 69.4,
            'measured_at': datetime.combine(self.end, time(14), ZoneInfo('Asia/Shanghai')).isoformat()})
        preview = calibration.preview(self.body())
        self.assertEqual(len(preview['snapshot']['used_measurements']), 13)
        unused = {row['id']: row['reason'] for row in preview['snapshot']['unused_measurements']}
        self.assertIn('缺少', unused[latest['measurement']['id']])
        self.assertIn('较晚', unused[self.measurements[-1]])

    def test_invalid_legacy_times_are_disclosed_and_local_window_uses_user_timezone(self):
        with connect() as db:
            db.execute("UPDATE users SET timezone='America/Los_Angeles'")
        self.seed_window()
        with connect() as db:
            db.execute("INSERT INTO body_measurements(id,user_id,measured_at,weight_kg,body_fat_pct) VALUES ('bad','local-user','not-a-time',70,20)")
        preview = calibration.preview(self.body())
        self.assertTrue(preview['can_apply'], preview['missing_fields'])
        self.assertEqual(preview['snapshot']['timezone'], 'America/Los_Angeles')
        self.assertEqual(preview['snapshot']['used_measurements'][0]['local_date'], self.start.isoformat())
        self.assertEqual(preview['snapshot']['unused_measurements'][0]['id'], 'bad')

    def test_stale_meal_or_measurement_or_date_previews_cannot_be_applied(self):
        self.seed_window()
        body = self.body()
        preview = calibration.preview(body)
        meal = get_meal(self.meals[0])
        update_meal(self.meals[0], {'version': meal['version'], 'items': [
            {'display_name': '修正摄入', 'amount': 1, 'unit': '份', 'kcal': 2100}]})
        with self.assertRaises(ApiError) as stale:
            calibration.apply(body | {'preview_fingerprint': preview['input_fingerprint']})
        self.assertEqual(stale.exception.status, 409)
        new_preview = calibration.preview(body)
        backfilled = service.add_measurement({'version': service.get_profile()['measurements_version'],
            'weight_kg': 70.1, 'body_fat_pct': 21.5,
            'measured_at': datetime.combine(self.start, time(14), ZoneInfo('Asia/Shanghai')).isoformat()})
        self.assertEqual(backfilled['profile']['version'], body['version'])
        with self.assertRaises(ApiError) as measurement_changed:
            calibration.apply(body | {'preview_fingerprint': new_preview['input_fingerprint']})
        self.assertEqual(measurement_changed.exception.status, 409)
        new_preview = calibration.preview(body)
        with patch('app.application.profile.calibration.today', return_value=(self.end + timedelta(days=2)).isoformat()):
            with self.assertRaises(ApiError) as date_changed:
                calibration.apply(body | {'preview_fingerprint': new_preview['input_fingerprint']})
        self.assertEqual(date_changed.exception.status, 409)
        with connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM metabolic_calibrations').fetchone()[0], 0)

    def test_parallel_confirmations_can_create_only_one_calibration(self):
        self.seed_window()
        body = self.body()
        preview = calibration.preview(body)
        request = body | {'preview_fingerprint': preview['input_fingerprint']}
        def apply():
            try:
                return calibration.apply(request)['calibration']['id']
            except ApiError as error:
                return error.status
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: apply(), range(2)))
        self.assertEqual(results.count(409), 1)
        with connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM metabolic_calibrations').fetchone()[0], 1)

    def test_restoring_activity_is_previewed_and_old_calibration_remains_readable(self):
        self.seed_window()
        adopted = self.adopt()
        body = {'version': adopted['profile']['version'], 'action': 'use_activity_factor'}
        preview = calibration.preview(body)
        self.assertEqual(service.get_profile()['target']['id'], adopted['target']['id'])
        restored = calibration.apply(body | {'preview_fingerprint': preview['input_fingerprint']})
        self.assertEqual(restored['metabolism']['tdee_method'], 'activity')
        self.assertIsNone(restored['target']['calibration_id'])
        self.assertEqual(restored['target']['tdee_kcal'], 2200)
        self.assertEqual(calibration.detail(adopted['calibration']['id'])['snapshot']['result']['paired_days'], 14)

    def test_calibration_and_source_restore_keep_goal_date_and_custom_adjustment(self):
        self.seed_window()
        deadline = (date.fromisoformat(today()) + timedelta(days=30)).isoformat()
        body = {'goal_type': 'fat_loss', 'target_weight_kg': 65, 'target_date': deadline,
                'calorie_adjustment_override': -350.25}
        preview = service.preview_goal(body)
        service.set_goal(body | {'preview_fingerprint': preview['input_fingerprint']})
        state = self.adopt()
        self.assertEqual(state['target']['kcal'], 2027)
        self.assertEqual(state['target']['inputs']['goal_target_date'], deadline)
        self.assertEqual(state['target']['inputs']['calorie_adjustment_kcal'], -350.25)
        state = service.update_profile({'version': state['profile']['version'],
            'occupation_activity': 'walking', 'average_steps_per_day': 9000})
        self.assertEqual(state['target']['tdee_kcal'], 2378)
        self.assertEqual(state['target']['inputs']['average_steps_per_day'], 9000)
        restore = {'version': state['profile']['version'], 'action': 'use_activity_factor'}
        proposal = calibration.preview(restore)
        restored = calibration.apply(restore | {'preview_fingerprint': proposal['input_fingerprint']})
        self.assertEqual(restored['target']['kcal'], 1850)
        self.assertEqual(restored['goal']['target_date'], deadline)
        self.assertEqual(restored['goal']['calorie_adjustment_override'], -350.25)

    def test_diet_erasure_clears_snapshots_and_targets_without_reviving_previous_activity_target(self):
        self.seed_window()
        adopted = self.adopt()
        self.assertEqual(deletion_preview('diet')['counts']['metabolic_calibrations'], 1)
        exported = export_data('diet')['tables']
        self.assertEqual(exported['metabolic_calibrations'][0]['snapshot']['result']['paired_days'], 14)
        self.assertTrue(all(row['calibration_id'] is not None for row in exported['nutrition_targets']))
        delete_data('diet', 'DELETE_DIET')
        state = service.get_profile()
        self.assertIsNone(state['calibration'])
        self.assertIsNone(state['target'])
        self.assertEqual(state['metabolism']['tdee_method'], 'trend')
        self.assertFalse(day_summary(today())['has_target'])
        with self.assertRaises(ApiError):
            recommend({})
        with self.assertRaises(ApiError) as removed:
            calibration.detail(adopted['calibration']['id'])
        self.assertEqual(removed.exception.status, 404)
        with connect() as db:
            for name in ('metabolic_calibrations', 'metabolic_calibration_meals', 'metabolic_calibration_measurements'):
                self.assertEqual(db.execute(f'SELECT COUNT(*) FROM {name}').fetchone()[0], 0)
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_source_measurement_hard_delete_cascades_and_invalidates_cached_target_days(self):
        self.seed_window()
        self.adopt()
        self.assertEqual(energy_series(today(), today())['series'][0]['target_days'], 1)
        with connect() as db:
            db.execute('DELETE FROM body_measurements WHERE id=?', (self.measurements[0],))
        self.assertIsNone(service.get_profile()['calibration'])
        self.assertFalse(day_summary(today())['has_target'])
        self.assertEqual(energy_series(today(), today())['series'][0]['target_days'], 0)
        restore = {'version': service.get_profile()['profile']['version'], 'action': 'use_activity_factor'}
        preview = calibration.preview(restore)
        self.assertTrue(preview['can_apply'])
        calibration.apply(restore | {'preview_fingerprint': preview['input_fingerprint']})
        self.assertTrue(day_summary(today())['has_target'])

    def test_failure_rolls_back_calibration_target_and_profile_and_unsupported_scope_is_blocked(self):
        self.seed_window()
        body = self.body()
        preview = calibration.preview(body)
        before = service.get_profile()
        with patch('app.application.profile.calibration._persist_target', side_effect=RuntimeError('disk failure')):
            with self.assertRaises(RuntimeError):
                calibration.apply(body | {'preview_fingerprint': preview['input_fingerprint']})
        self.assertEqual(service.get_profile(), before)
        settings = before['metabolism']
        blocked = {key: settings[key] for key in ('version', 'bmr_method', 'manual_bmr_kcal', 'activity_factor_override', 'locked_fields', 'target_eligibility')}
        blocked['target_eligibility'] = 'pregnancy_lactation'
        proposal = metabolism.preview(blocked)
        metabolism.update(blocked | {'preview_fingerprint': proposal['input_fingerprint']})
        self.assertFalse(calibration.preview(self.body())['can_apply'])

    def test_malformed_options_and_extreme_inconsistent_estimates_are_rejected(self):
        for changes in ({'days': True}, {'days': 13}, {'days': 29}, {'intake_complete': 'yes'},
                        {'measurements_reviewed': None}, {'action': 'other'}):
            with self.assertRaises(ApiError):
                calibration.preview(self.body(**changes))
        self.seed_window()
        with connect() as db:
            db.execute('UPDATE meal_items SET kcal=100')
        preview = calibration.preview(self.body())
        self.assertFalse(preview['can_apply'])
        self.assertIsNone(preview['proposed_target'])
        self.assertTrue(any('BMR' in field for field in preview['missing_fields']))

    def test_recomposition_at_constant_weight_does_not_imply_zero_stored_energy_change(self):
        points = [{'day_index': index, 'weight_kg': 70, 'body_fat_pct': 20 - index * 0.1} for index in range(7)]
        result = observed_energy_balance(points, 2000)
        self.assertEqual(result['weight_kg_per_week'], 0)
        self.assertEqual(result['fat_mass_kg_per_week'], -0.49)
        self.assertEqual(result['tdee_kcal'], 2533.7)

    def test_device_history_erasure_removes_derived_calibration_even_with_current_manual_weight(self):
        self.seed_window()
        device = connect_device({'provider': 'health_connect'})
        stamp = datetime.combine(self.start, time(13), ZoneInfo('Asia/Shanghai')).isoformat()
        import_samples(device['id'], {'samples': [
            {'external_id': 'calibration-weight', 'sample_type': 'body_weight', 'local_date': self.start.isoformat(), 'value': 70, 'start_at': stamp},
            {'external_id': 'calibration-fat', 'sample_type': 'body_fat', 'local_date': self.start.isoformat(), 'value': 15 / 70 * 100, 'start_at': stamp},
        ]})
        adopted = self.adopt()
        self.assertIsNone(adopted['measurement']['device_sample_id'])
        self.assertEqual(deletion_preview('fitness')['counts']['metabolic_calibrations'], 1)
        self.assertEqual(len(export_data('fitness')['tables']['metabolic_calibrations']), 1)
        removed = disconnect(device['id'], delete_history=True)
        self.assertGreaterEqual(removed['removed_targets'], 1)
        self.assertFalse(removed['target_recalculated'])
        self.assertIsNone(service.get_profile()['calibration'])
        self.assertFalse(day_summary(today())['has_target'])

    def test_fitness_erasure_preserves_calibrations_with_only_manual_sources(self):
        self.seed_window()
        adopted = self.adopt()
        self.assertEqual(deletion_preview('fitness')['counts']['metabolic_calibrations'], 0)
        self.assertEqual(export_data('fitness')['tables']['metabolic_calibrations'], [])
        delete_data('fitness', 'DELETE_FITNESS')
        self.assertEqual(service.get_profile()['calibration']['id'], adopted['calibration']['id'])

    def test_unrelated_device_history_erasure_preserves_manual_target_history(self):
        self.seed_window()
        adopted = self.adopt()
        with connect() as db:
            target_ids = {row[0] for row in db.execute('SELECT id FROM nutrition_targets')}
        device = connect_device({'provider': 'health_connect'})
        import_samples(device['id'], {'samples': [{'external_id': 'old-unrelated-weight', 'sample_type': 'body_weight',
            'local_date': '2020-01-01', 'start_at': '2020-01-01T04:00:00Z', 'value': 71}]})
        self.assertEqual(deletion_preview('fitness')['counts']['nutrition_targets'], 0)
        self.assertEqual(export_data('fitness')['tables']['nutrition_targets'], [])
        delete_data('fitness', 'DELETE_FITNESS')
        self.assertEqual(service.get_profile()['calibration']['id'], adopted['calibration']['id'])
        with connect() as db:
            self.assertTrue(target_ids <= {row[0] for row in db.execute('SELECT id FROM nutrition_targets')})

    def test_upgrade_defaults_to_activity_without_inventing_old_calibrations(self):
        legacy = Path(self.temp.name) / 'old-migrations'
        legacy.mkdir()
        for migration in database.MIGRATIONS.glob('*.sql'):
            if migration.name < '028':
                shutil.copyfile(migration, legacy / migration.name)
        with patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'old.sqlite3')}):
            with patch.object(database, 'MIGRATIONS', legacy):
                migrate()
                # Populate the legacy schema directly below; do not run a newer catalogue seeder.
                with connect() as db:
                    db.execute('UPDATE profiles SET manual_bmr_kcal=1600,activity_factor_override=1.5')
            migrate()
            state = service.get_profile()
            self.assertEqual(state['metabolism']['manual_bmr_kcal'], 1600)
            self.assertEqual(state['metabolism']['activity_factor_override'], 1.5)
            self.assertEqual(state['metabolism']['tdee_method'], 'activity')
            self.assertIsNone(state['calibration'])
            self.assertEqual(calibration.history()['items'], [])
