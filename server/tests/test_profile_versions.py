import os
import shutil
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from pathlib import Path
from unittest.mock import patch

from app.application.profile import service
from app.application.profile.privacy import delete_data
from app.application.recommendation.chat import new_chat, send_message
from app.application.recommendation.service import recommend
from app.infrastructure.db import database
from app.infrastructure.db.database import connect, migrate
from app.infrastructure.db.seed import seed
from app.shared.errors import ApiError
from tests.profile_fixture import confirm_nutrition_scope, save_measurement, save_preferences


class ProfileVersionTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'profile.sqlite3')})
        self.environment.start()
        migrate()
        seed()
        confirm_nutrition_scope()

    def tearDown(self):
        self.environment.stop()
        self.temp.cleanup()

    def onboard(self):
        current = service.get_profile()
        service.update_profile({'version': current['profile']['version'], 'birth_date': '1998-01-01',
                                'formula_sex': 'male', 'height_cm': 175})
        save_measurement({'version': service.get_profile()['measurements_version'], 'weight_kg': 70})
        preview = service.preview_goal({'goal_type': 'maintenance'})
        return service.set_goal({'goal_type': 'maintenance', 'preview_fingerprint': preview['input_fingerprint']})

    def test_parallel_profile_edits_commit_one_complete_body_and_target_snapshot(self):
        current = self.onboard()
        barrier = threading.Barrier(2)
        def edit(height):
            barrier.wait(timeout=5)
            try:
                return service.update_profile({'version': current['profile']['version'], 'height_cm': height, 'height_reviewed': True})
            except ApiError as error:
                return error
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(edit, [176, 180]))
        self.assertEqual(len([result for result in results if isinstance(result, dict)]), 1)
        self.assertEqual([result.status for result in results if isinstance(result, ApiError)], [409])
        saved = service.get_profile()
        self.assertEqual(saved['profile']['height_cm'], saved['target']['inputs']['height_cm'])
        self.assertEqual(saved['profile']['profile_version'], saved['target']['profile_version'])
        self.assertNotEqual(saved['profile']['version'], current['profile']['version'])

    def test_preference_conflict_never_removes_new_allergies_and_unrelated_resources_keep_versions(self):
        original = service.get_profile()
        changed = save_preferences({'version': original['preferences_version'], 'allergies': ['milk'],
                                           'restrictions': ['vegetarian'], 'preferences': []})
        with self.assertRaises(ApiError) as stale:
            save_preferences({'version': original['preferences_version'], 'allergies': [],
                                     'restrictions': [], 'preferences': []})
        self.assertEqual(stale.exception.status, 409)
        self.assertEqual(service.get_profile()['allergies'], ['milk'])
        self.assertEqual(changed['profile']['version'], original['profile']['version'])
        self.assertEqual(changed['training']['version'], original['training']['version'])
        self.assertIsNotNone(changed['preferences_updated_at'])
        edited = service.update_profile({'version': original['profile']['version'], 'display_name': 'new name'})
        self.assertEqual(edited['preferences_version'], changed['preferences_version'])
        self.assertIsNone(edited['profile']['formula_sex'])

    def test_training_partial_edit_preserves_other_fields_and_stale_or_fractional_edits_fail(self):
        current = service.get_profile()['training']
        updated = service.set_training_profile({'version': current['version'], 'days_per_week': 5, 'equipment': ['哑铃']})['training']
        self.assertEqual(updated['session_minutes'], current['session_minutes'])
        self.assertEqual(updated['active_kcal_goal'], current['active_kcal_goal'])
        with self.assertRaises(ApiError) as stale:
            service.set_training_profile({'version': current['version'], 'equipment': []})
        self.assertEqual(stale.exception.status, 409)
        for value in (3.5, True):
            with self.assertRaises(ApiError):
                service.set_training_profile({'version': updated['version'], 'days_per_week': value})
        self.assertEqual(service.get_profile()['training'], updated)

    def test_missing_versions_and_invalid_lists_do_not_clear_current_preferences(self):
        original = service.get_profile()
        for action in (service.update_profile, service.set_training_profile, save_preferences):
            with self.assertRaises(ApiError) as missing:
                action({})
            self.assertEqual(missing.exception.code, 'VALIDATION_ERROR')
        self.assertEqual(service.get_profile(), original)
        base = {'version': original['preferences_version'], 'allergies': [], 'restrictions': [], 'preferences': []}
        for changes in ({'allergies': [{}]}, {'restrictions': [True]}, {'preferences': [{'category': 1, 'value_code': 'x'}]},
                        {'dining': {'max_cost_cny': True}}, {'dining': {'max_cook_minutes': 5.2}}):
            with self.assertRaises(ApiError):
                save_preferences(base | changes)
        self.assertEqual(service.get_profile(), original)

    def test_goal_requires_a_valid_preview_and_binds_target_weight_and_current_measurement(self):
        before = self.onboard()
        for value in (None, True, 1, 'outdated'):
            with self.assertRaises(ApiError) as missing:
                service.set_goal({'goal_type': 'muscle_gain', 'preview_fingerprint': value})
            self.assertEqual(missing.exception.code, 'VALIDATION_ERROR')
        preview = service.preview_goal({'goal_type': 'muscle_gain', 'target_weight_kg': 75})
        with self.assertRaises(ApiError) as changed_weight:
            service.set_goal({'goal_type': 'muscle_gain', 'target_weight_kg': 76, 'preview_fingerprint': preview['input_fingerprint']})
        self.assertEqual(changed_weight.exception.status, 409)
        self.assertEqual(service.get_profile()['goal']['id'], before['goal']['id'])
        save_measurement({'version': service.get_profile()['measurements_version'], 'weight_kg': 71})
        with self.assertRaises(ApiError) as changed_measurement:
            service.set_goal({'goal_type': 'muscle_gain', 'target_weight_kg': 75, 'preview_fingerprint': preview['input_fingerprint']})
        self.assertEqual(changed_measurement.exception.status, 409)

    def test_parallel_goal_confirmations_cannot_both_consume_the_same_preview(self):
        self.onboard()
        preview = service.preview_goal({'goal_type': 'muscle_gain'})
        barrier = threading.Barrier(2)
        def confirm(_):
            barrier.wait(timeout=5)
            try:
                return service.set_goal({'goal_type': 'muscle_gain', 'preview_fingerprint': preview['input_fingerprint']})
            except ApiError as error:
                return error
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(confirm, [0, 1]))
        self.assertEqual(len([result for result in results if isinstance(result, dict)]), 1)
        self.assertEqual([result.status for result in results if isinstance(result, ApiError)], [409])
        with connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM goals').fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM goals WHERE status='ACTIVE'").fetchone()[0], 1)

    def test_measurement_arriving_during_confirmation_waits_and_recalculates_the_confirmed_goal(self):
        self.onboard()
        preview = service.preview_goal({'goal_type': 'muscle_gain'})
        validated, release, attempting = threading.Event(), threading.Event(), threading.Event()
        original = service._goal_preview
        def pause(*args):
            value = original(*args)
            validated.set()
            if not release.wait(timeout=5):
                raise RuntimeError('test release timed out')
            return value
        def measure():
            attempting.set()
            return save_measurement({'version': service.get_profile()['measurements_version'], 'weight_kg': 73})
        with ThreadPoolExecutor(max_workers=2) as pool, patch.object(service, '_goal_preview', side_effect=pause):
            confirmed = pool.submit(service.set_goal, {'goal_type': 'muscle_gain', 'preview_fingerprint': preview['input_fingerprint']})
            try:
                self.assertTrue(validated.wait(timeout=3))
                measurement = pool.submit(measure)
                self.assertTrue(attempting.wait(timeout=3))
                with self.assertRaises(TimeoutError):
                    measurement.result(timeout=0.15)
            finally:
                release.set()
            confirmed.result(timeout=5)
            measurement.result(timeout=5)
        state = service.get_profile()
        self.assertEqual(state['goal']['goal_type'], 'muscle_gain')
        self.assertEqual(state['target']['inputs']['weight_kg'], 73)
        self.assertEqual(state['target']['measurement_id'], state['measurement']['id'])

    def test_target_failure_rolls_back_profile_and_new_measurement_changes(self):
        before = self.onboard()
        with connect() as db:
            count = db.execute('SELECT COUNT(*) FROM body_measurements').fetchone()[0]
        for action in (lambda: service.update_profile({'version': before['profile']['version'], 'height_cm': 180, 'height_reviewed': True}),
                       lambda: save_measurement({'version': service.get_profile()['measurements_version'], 'weight_kg': 80})):
            with patch.object(service, '_persist_target', side_effect=RuntimeError('synthetic disk failure')):
                with self.assertRaises(RuntimeError):
                    action()
            self.assertEqual(service.get_profile(), before)
            with connect() as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM body_measurements').fetchone()[0], count)

    def test_full_erasure_invalidates_all_profile_versions_and_empty_goal_previews(self):
        original = service.get_profile()
        preview = service.preview_goal({'goal_type': 'maintenance'})
        delete_data('all', 'DELETE_ALL')
        for action, body in ((service.update_profile, {'version': original['profile']['version'], 'display_name': 'stale'}),
                             (service.set_training_profile, {'version': original['training']['version'], 'level': 'advanced'}),
                             (save_preferences, {'version': original['preferences_version'], 'allergies': [], 'restrictions': [], 'preferences': []}),
                             (service.set_goal, {'goal_type': 'maintenance', 'preview_fingerprint': preview['input_fingerprint']})):
            with self.assertRaises(ApiError) as stale:
                action(body)
            self.assertEqual(stale.exception.status, 409)
        self.assertIsNone(service.get_profile()['goal'])

    def test_late_agent_results_cannot_publish_after_allergy_settings_change(self):
        self.onboard()
        chat_id = new_chat()['id']
        def change(*args, **kwargs):
            state = service.get_profile()
            allergens = ['egg'] if state['allergies'] == ['milk'] else ['milk']
            save_preferences({'version': state['preferences_version'], 'allergies': allergens, 'restrictions': [], 'preferences': []})
            return {'reply': 'stale advice'}
        with patch('app.application.recommendation.chat.invoke', side_effect=change):
            with self.assertRaises(ApiError) as stale_chat:
                send_message(chat_id, 'give advice')
        self.assertEqual(stale_chat.exception.status, 409)
        with patch('app.application.recommendation.service.configured', return_value=True), \
                patch('app.application.recommendation.service.invoke', side_effect=change):
            with self.assertRaises(ApiError) as stale_recommendation:
                recommend({'meal_type': 'dinner'})
        self.assertEqual(stale_recommendation.exception.status, 409)
        self.assertEqual(service.get_profile()['allergies'], ['egg'])
        with connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM chat_messages').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM recommendation_sessions').fetchone()[0], 0)

    def test_upgrade_preserves_existing_profile_allergies_and_training_values(self):
        legacy = Path(self.temp.name) / 'legacy-migrations'
        legacy.mkdir()
        for migration in database.MIGRATIONS.glob('*.sql'):
            if migration.name < '024':
                shutil.copyfile(migration, legacy / migration.name)
        with patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'legacy.sqlite3')}):
            with patch.object(database, 'MIGRATIONS', legacy):
                migrate()
                # Populate the legacy schema directly below; do not run a newer catalogue seeder.
                with connect() as db:
                    db.execute("UPDATE profiles SET height_cm=180 WHERE user_id='local-user'")
                    db.execute("UPDATE training_profiles SET days_per_week=5,equipment_json='[\"哑铃\"]' WHERE user_id='local-user'")
                    db.execute("INSERT INTO user_allergies(id,user_id,allergen_code) VALUES ('legacy-allergy','local-user','milk')")
            migrate()
            state = service.get_profile()
            self.assertEqual(state['profile']['height_cm'], 180)
            self.assertEqual(state['training']['equipment'], ['哑铃'])
            self.assertEqual(state['training']['days_per_week'], 5)
            self.assertEqual(state['allergies'], ['milk'])
            self.assertIsNone(state['preferences_updated_at'])
            self.assertEqual(state['profile']['version'], '1:1')
