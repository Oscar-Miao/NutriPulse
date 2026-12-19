import json
import os
import shutil
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from app.application.profile import metabolism, service
from app.application.profile.privacy import delete_data, export_data
from app.infrastructure.db import database
from app.infrastructure.db.database import connect, migrate
from app.infrastructure.db.seed import seed
from app.shared.errors import ApiError
from tests.profile_fixture import confirm_nutrition_scope, save_measurement


class MetabolismSettingsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'metabolism.sqlite3')})
        self.environment.start()
        migrate()
        seed()
        confirm_nutrition_scope()

    def tearDown(self):
        self.environment.stop()
        self.temp.cleanup()

    def onboard(self):
        state = service.get_profile()
        service.update_profile({'version': state['profile']['version'], 'birth_date': '1998-01-01',
                                'height_cm': 175, 'formula_sex': 'male'})
        save_measurement({'version': service.get_profile()['measurements_version'], 'weight_kg': 70})
        preview = service.preview_goal({'goal_type': 'maintenance'})
        return service.set_goal({'goal_type': 'maintenance', 'preview_fingerprint': preview['input_fingerprint']})

    def body(self, state=None, **changes):
        settings = (state or service.get_profile())['metabolism']
        return {key: settings[key] for key in ('bmr_method', 'manual_bmr_kcal', 'activity_factor_override', 'locked_fields', 'version', 'target_eligibility')} | changes

    def confirm(self, body):
        preview = metabolism.preview(body)
        return metabolism.update(body | {'preview_fingerprint': preview['input_fingerprint']})

    def test_preview_is_read_only_and_manual_bmr_precision_and_sources_are_preserved(self):
        before = self.onboard()
        body = self.body(before, bmr_method='manual', manual_bmr_kcal=1500.25, activity_factor_override=1.5)
        preview = metabolism.preview(body)
        self.assertEqual(service.get_profile(), before)
        self.assertEqual(preview['proposed_target']['bmr_kcal'], 1500.25)
        self.assertEqual(preview['proposed_target']['tdee_kcal'], 2250)
        after = metabolism.update(body | {'preview_fingerprint': preview['input_fingerprint']})
        self.assertEqual(after['metabolism']['manual_bmr_kcal'], 1500.25)
        self.assertEqual(after['target']['inputs']['manual_bmr_kcal'], 1500.25)
        self.assertEqual(after['target']['inputs']['profile_edit_version'], after['profile']['version'])
        self.assertIn('manual-bmr-v1', after['target']['algorithm_version'])

    def test_manual_bmr_needs_adult_birth_date_but_not_formula_sex_height_or_measurement(self):
        empty = service.get_profile()
        pending = self.confirm(self.body(empty, bmr_method='manual', manual_bmr_kcal=1600))
        self.assertIsNone(pending['target'])
        self.assertIn('出生日期', metabolism.preview(self.body(pending))['missing_fields'])
        service.update_profile({'version': pending['profile']['version'], 'birth_date': '1998-01-01'})
        preview = service.preview_goal({'goal_type': 'maintenance'})
        self.assertTrue(preview['ready'])
        saved = service.set_goal({'goal_type': 'maintenance', 'preview_fingerprint': preview['input_fingerprint']})
        self.assertEqual(saved['target']['bmr_kcal'], 1600)
        self.assertIsNone(saved['target']['measurement_id'])
        self.assertIsNone(saved['profile']['formula_sex'])
        self.assertIsNone(saved['profile']['height_cm'])

    def test_locks_remain_exact_after_measurements_and_goal_switches(self):
        self.onboard()
        locks = {'kcal': 1800.5, 'protein_g': 110.25, 'fiber_g': 32.5, 'water_ml': 2600}
        saved = self.confirm(self.body(locked_fields=locks))
        for key, value in locks.items():
            self.assertEqual(saved['target'][key], value)
        measured = save_measurement({'version': service.get_profile()['measurements_version'], 'weight_kg': 75})
        preview = service.preview_goal({'goal_type': 'muscle_gain'})
        changed = service.set_goal({'goal_type': 'muscle_gain', 'preview_fingerprint': preview['input_fingerprint']})
        for state in (measured, changed):
            self.assertEqual(state['target']['locked_fields'], locks)
            for key, value in locks.items():
                self.assertEqual(state['target'][key], value)
        self.assertNotEqual(saved['target']['carb_g'], changed['target']['carb_g'])
        self.assertIn('+locks-v1', changed['target']['algorithm_version'])

    def test_all_locked_macros_derive_energy_and_locked_energy_keeps_display_precision(self):
        self.onboard()
        locks = {'carb_g': 200, 'protein_g': 150, 'fat_g': 60}
        saved = self.confirm(self.body(locked_fields=locks))
        self.assertEqual(saved['target']['kcal'], 1940)
        self.assertEqual(saved['target']['inputs']['allocation_basis'], 'locked_macros')
        adjusted = self.confirm(self.body(locked_fields=locks | {'kcal': 1940.4}))
        self.assertEqual(adjusted['target']['kcal'], 1940.4)

    def test_unlocked_energy_accounts_for_locked_macro_minimum_without_blocking_new_measurements(self):
        self.onboard()
        saved = self.confirm(self.body(locked_fields={'protein_g': 1000}))
        self.assertEqual(saved['target']['kcal'], 4000)
        self.assertEqual(saved['target']['inputs']['allocation_basis'], 'locked_macros_minimum')
        measured = save_measurement({'version': service.get_profile()['measurements_version'], 'weight_kg': 65})
        self.assertEqual(measured['target']['protein_g'], 1000)
        self.assertEqual(measured['target']['kcal'], 4000)

    def test_conflicting_and_malformed_configuration_is_rejected_even_without_a_ready_profile(self):
        state = service.get_profile()
        invalid = [
            {'bmr_method': 'manual', 'manual_bmr_kcal': None}, {'manual_bmr_kcal': True},
            {'manual_bmr_kcal': float('nan')}, {'activity_factor_override': .5}, {'activity_factor_override': 6},
            {'locked_fields': {'water_ml': 12.5}}, {'locked_fields': {'kcal': 0}},
            {'locked_fields': {'kcal': 100, 'protein_g': 100}},
            {'locked_fields': {'carb_g': 0, 'protein_g': 0, 'fat_g': 0}},
            {'locked_fields': {'kcal': 1000, 'carb_g': 100, 'protein_g': 100, 'fat_g': 100}},
            {'locked_fields': {'protein_g': True}}, {'locked_fields': {'unknown': 1}},
        ]
        for change in invalid:
            with self.subTest(change=change), self.assertRaises(ApiError) as invalid_request:
                metabolism.preview(self.body(state, **change))
            self.assertEqual(invalid_request.exception.code, 'VALIDATION_ERROR')
        self.assertEqual(service.get_profile(), state)

    def test_new_measurement_or_changed_request_invalidates_a_preview(self):
        self.onboard()
        body = self.body(bmr_method='manual', manual_bmr_kcal=1600)
        preview = metabolism.preview(body)
        with self.assertRaises(ApiError) as changed:
            metabolism.update(body | {'manual_bmr_kcal': 1700, 'preview_fingerprint': preview['input_fingerprint']})
        self.assertEqual(changed.exception.status, 409)
        save_measurement({'version': service.get_profile()['measurements_version'], 'weight_kg': 73})
        before = service.get_profile()
        with self.assertRaises(ApiError) as measured:
            metabolism.update(body | {'preview_fingerprint': preview['input_fingerprint']})
        self.assertEqual(measured.exception.status, 409)
        self.assertEqual(service.get_profile(), before)

    def test_switching_to_a_formula_with_missing_inputs_keeps_the_current_manual_target(self):
        state = service.get_profile()
        configured = self.confirm(self.body(state, bmr_method='manual', manual_bmr_kcal=1600))
        service.update_profile({'version': configured['profile']['version'], 'birth_date': '1998-01-01'})
        preview = service.preview_goal({'goal_type': 'maintenance'})
        before = service.set_goal({'goal_type': 'maintenance', 'preview_fingerprint': preview['input_fingerprint']})
        formula = self.body(before, bmr_method='mifflin', manual_bmr_kcal=None)
        proposal = metabolism.preview(formula)
        self.assertFalse(proposal['can_save'])
        with self.assertRaises(ApiError):
            metabolism.update(formula | {'preview_fingerprint': proposal['input_fingerprint']})
        self.assertEqual(service.get_profile(), before)

    def test_unlock_restores_automatic_allocations_and_retains_historical_values(self):
        before = self.onboard()
        locked = self.confirm(self.body(bmr_method='manual', manual_bmr_kcal=1800, locked_fields={'protein_g': 110.5}))
        restored = self.confirm(self.body(bmr_method='mifflin', manual_bmr_kcal=None, locked_fields={}))
        self.assertEqual(restored['target']['locked_fields'], {})
        self.assertEqual(restored['target']['kcal'], before['target']['kcal'])
        self.assertEqual(restored['target']['algorithm_version'], 'mifflin-v1')
        with connect() as db:
            old = db.execute('SELECT kcal,locked_fields_json,input_snapshot_json FROM nutrition_targets WHERE id=?', (locked['target']['id'],)).fetchone()
        self.assertEqual(old['kcal'], locked['target']['kcal'])
        self.assertEqual(json.loads(old['locked_fields_json']), {'protein_g': 110.5})
        self.assertEqual(json.loads(old['input_snapshot_json'])['bmr_method'], 'manual')

    def test_two_parallel_confirmations_create_only_one_configuration_revision(self):
        before = self.onboard()
        body = self.body(before, bmr_method='manual', manual_bmr_kcal=1600)
        body['preview_fingerprint'] = metabolism.preview(body)['input_fingerprint']
        barrier = threading.Barrier(2)
        def save(_):
            barrier.wait(timeout=5)
            try:
                return metabolism.update(body)
            except ApiError as error:
                return error
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(save, [0, 1]))
        self.assertEqual(len([value for value in results if isinstance(value, dict)]), 1)
        self.assertEqual([value.status for value in results if isinstance(value, ApiError)], [409])
        self.assertEqual(service.get_profile()['profile']['profile_version'], before['profile']['profile_version'] + 1)

    def test_target_failure_rolls_back_configuration_and_erasure_resets_all_settings(self):
        before = self.onboard()
        body = self.body(before, bmr_method='manual', manual_bmr_kcal=1600, locked_fields={'protein_g': 110})
        preview = metabolism.preview(body)
        with patch('app.application.profile.metabolism._persist_target', side_effect=RuntimeError('synthetic failure')):
            with self.assertRaises(RuntimeError):
                metabolism.update(body | {'preview_fingerprint': preview['input_fingerprint']})
        self.assertEqual(service.get_profile(), before)
        saved = self.confirm(body)
        self.assertEqual(export_data('profile')['tables']['profiles'][0]['bmr_method'], 'manual')
        delete_data('profile', 'DELETE_PROFILE')
        clean = service.get_profile()['metabolism']
        self.assertEqual((clean['bmr_method'], clean['manual_bmr_kcal'], clean['activity_factor_override'], clean['locked_fields']),
                         ('mifflin', None, None, {}))
        with self.assertRaises(ApiError):
            metabolism.preview(self.body(saved))

    def test_upgrade_keeps_formula_inputs_and_initializes_unlocked_settings(self):
        legacy = Path(self.temp.name) / 'legacy-migrations'
        legacy.mkdir()
        for migration in database.MIGRATIONS.glob('*.sql'):
            if migration.name < '025':
                shutil.copyfile(migration, legacy / migration.name)
        with patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'legacy.sqlite3')}):
            with patch.object(database, 'MIGRATIONS', legacy):
                migrate()
                # Populate the legacy schema directly below; do not run a newer catalogue seeder.
                with connect() as db:
                    db.execute("UPDATE profiles SET height_cm=180,formula_sex='female',birth_date='1998-01-01' WHERE user_id='local-user'")
            migrate()
            state = service.get_profile()
            self.assertEqual(state['profile']['height_cm'], 180)
            self.assertEqual(state['profile']['formula_sex'], 'female')
            self.assertEqual(state['metabolism']['bmr_method'], 'mifflin')
            self.assertEqual(state['metabolism']['locked_fields'], {})
            self.assertEqual(state['profile']['version'], '1:1')
