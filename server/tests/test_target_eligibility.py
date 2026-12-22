import json
import os
import shutil
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from app.application.analytics.service import day_summary, energy_series, habit_summary, macro_summary
from app.application.profile import metabolism, service
from app.application.profile.privacy import delete_data, export_data
from app.application.nutrition.service import add_water
from app.application.recommendation.chat import new_chat, send_message, accept_proposal
from app.application.recommendation.service import recommend, accept
from app.infrastructure.db import database
from app.infrastructure.db.database import connect, migrate
from app.infrastructure.db.seed import seed
from app.shared.errors import ApiError
from app.shared.util import today
from tests.profile_fixture import confirm_nutrition_scope


class TargetEligibilityTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'eligibility.sqlite3')})
        self.environment.start()
        migrate()
        seed()

    def tearDown(self):
        self.environment.stop()
        self.temp.cleanup()

    def body(self, **changes):
        settings = service.get_profile()['metabolism']
        return {key: settings[key] for key in ('version', 'bmr_method', 'manual_bmr_kcal',
                                              'activity_factor_override', 'locked_fields', 'target_eligibility')} | changes

    def confirm(self, **changes):
        body = self.body(**changes)
        preview = metabolism.preview(body)
        return metabolism.update(body | {'preview_fingerprint': preview['input_fingerprint']})

    def onboard(self):
        confirm_nutrition_scope('1998-01-01')
        self.confirm(bmr_method='manual', manual_bmr_kcal=1600, locked_fields={'kcal': 1800, 'protein_g': 110})
        preview = service.preview_goal({'goal_type': 'maintenance'})
        return service.set_goal({'goal_type': 'maintenance', 'preview_fingerprint': preview['input_fingerprint']})

    def test_unknown_never_generates_a_target_or_calls_a_recipe_or_chat_agent(self):
        state = service.get_profile()
        self.assertEqual(state['metabolism']['target_eligibility'], 'unknown')
        self.assertIsNone(state['metabolism']['target_eligibility_checked_at'])
        service.update_profile({'version': state['profile']['version'], 'birth_date': '1998-01-01',
                                'height_cm': 175, 'formula_sex': 'male'})
        service.add_measurement({'version': service.get_profile()['measurements_version'], 'weight_kg': 70})
        preview = service.preview_goal({'goal_type': 'fat_loss'})
        self.assertFalse(preview['can_activate'])
        self.assertIsNone(preview['proposed_target'])
        with self.assertRaises(ApiError):
            service.set_goal({'goal_type': 'fat_loss', 'preview_fingerprint': preview['input_fingerprint']})
        chat_id = new_chat()['id']
        with patch('app.application.recommendation.service.invoke') as recipe_agent, \
                patch('app.application.recommendation.chat.invoke') as chat_agent:
            for action in (lambda: recommend({}), lambda: send_message(chat_id, '吃什么')):
                with self.assertRaises(ApiError) as unavailable:
                    action()
                self.assertEqual(unavailable.exception.code, 'TARGET_NOT_APPLICABLE')
            recipe_agent.assert_not_called()
            chat_agent.assert_not_called()
        self.assertFalse(day_summary(today())['has_target'])

    def test_pregnancy_special_condition_and_uncertainty_stop_locked_manual_targets(self):
        for status in ('pregnancy_lactation', 'special_condition', 'unknown'):
            with self.subTest(status=status):
                self.onboard()
                before = service.get_profile()
                body = self.body(target_eligibility=status)
                preview = metabolism.preview(body)
                self.assertEqual(service.get_profile(), before)
                self.assertTrue(preview['can_save'])
                self.assertIsNone(preview['proposed_target'])
                stopped = metabolism.update(body | {'preview_fingerprint': preview['input_fingerprint']})
                self.assertIsNone(stopped['target'])
                self.assertEqual(stopped['metabolism']['locked_fields'], {'kcal': 1800, 'protein_g': 110})
                self.assertFalse(service.preview_goal({'goal_type': 'recovery'})['can_activate'])
                self.assertIsNone(service.add_measurement({'version': service.get_profile()['measurements_version'], 'weight_kg': 71})['target'])
                self.assertFalse(day_summary(today())['has_target'])
                with connect() as db:
                    saved = db.execute('SELECT * FROM nutrition_targets WHERE id=?', (before['target']['id'],)).fetchone()
                    self.assertEqual(saved['kcal'], 1800)
                    self.assertIsNotNone(saved['suspended_at'])

    def test_suspension_invalidates_cached_energy_and_macro_targets_but_preserves_previous_days(self):
        state = self.onboard()
        day = today()
        yesterday = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
        with connect() as db:
            db.execute('UPDATE nutrition_targets SET effective_from=? WHERE id=?', (yesterday, state['target']['id']))
        add_water({'local_date': yesterday, 'amount_ml': 2400}, 'eligibility-water')
        self.assertEqual(energy_series(yesterday, day)['series'][-1]['target_days'], 1)
        self.confirm(target_eligibility='pregnancy_lactation')
        series = energy_series(yesterday, day)['series']
        self.assertEqual([row['target_days'] for row in series], [1, 0])
        self.assertIsNone(series[-1]['net_kcal'])
        self.assertEqual(macro_summary(yesterday, day)['target_days'], 1)
        self.assertEqual(habit_summary(yesterday, day)['water']['evaluated_goal_days'], 1)
        self.assertTrue(day_summary(yesterday)['has_target'])
        self.assertFalse(day_summary(day)['has_target'])

    def test_suspension_date_uses_the_users_timezone(self):
        state = self.onboard()
        with connect() as db:
            db.execute("UPDATE nutrition_targets SET effective_from='2026-11-01',suspended_at='2026-11-02T01:00:00+00:00' WHERE id=?", (state['target']['id'],))
        self.assertTrue(day_summary('2026-11-01')['has_target'])
        self.assertFalse(day_summary('2026-11-02')['has_target'])
        with connect() as db:
            db.execute("UPDATE users SET timezone='America/Los_Angeles'")
        self.assertFalse(day_summary('2026-11-01')['has_target'])

    def test_reenabling_requires_confirmation_and_keeps_suspended_snapshots(self):
        before = self.onboard()
        self.confirm(target_eligibility='special_condition')
        body = self.body(target_eligibility='eligible')
        preview = metabolism.preview(body)
        self.assertIsNotNone(preview['proposed_target'])
        self.assertIsNone(service.get_profile()['target'])
        enabled = metabolism.update(body | {'preview_fingerprint': preview['input_fingerprint']})
        self.assertNotEqual(enabled['target']['id'], before['target']['id'])
        self.assertEqual(enabled['target']['inputs']['target_eligibility'], 'eligible')
        self.assertIsNotNone(enabled['metabolism']['target_eligibility_checked_at'])
        self.assertEqual(enabled['target']['kcal'], 1800)
        with connect() as db:
            self.assertIsNotNone(db.execute('SELECT suspended_at FROM nutrition_targets WHERE id=?', (before['target']['id'],)).fetchone()[0])

    def test_eligibility_cannot_bypass_birth_date_or_minor_checks(self):
        self.confirm(target_eligibility='eligible', bmr_method='manual', manual_bmr_kcal=1600)
        preview = service.preview_goal({'goal_type': 'maintenance'})
        self.assertFalse(preview['ready'])
        self.assertFalse(preview['can_activate'])
        self.assertIn('出生日期', preview['missing_fields'])
        with self.assertRaises(ApiError):
            service.set_goal({'goal_type': 'maintenance', 'preview_fingerprint': preview['input_fingerprint']})
        with self.assertRaises(ApiError):
            recommend({})
        # A corrupt/legacy DB value is still checked before calculation.
        with connect() as db:
            db.execute("UPDATE profiles SET birth_date='2020-01-01'")
        preview = service.preview_goal({'goal_type': 'maintenance'})
        self.assertIsNone(preview['proposed_target'])
        self.assertFalse(preview['can_activate'])
        with self.assertRaises(ApiError):
            service.set_goal({'goal_type': 'maintenance', 'preview_fingerprint': preview['input_fingerprint']})
        with self.assertRaises(ApiError):
            recommend({})

    def test_invalid_and_stale_scope_settings_cannot_replace_a_new_decision(self):
        state = self.onboard()
        for value in (None, True, [], 'pregnant', 1):
            with self.assertRaises(ApiError):
                metabolism.preview(self.body(target_eligibility=value))
        body = self.body(target_eligibility='eligible')
        preview = metabolism.preview(body)
        self.confirm(target_eligibility='pregnancy_lactation')
        with self.assertRaises(ApiError) as stale:
            metabolism.update(body | {'preview_fingerprint': preview['input_fingerprint']})
        self.assertEqual(stale.exception.status, 409)
        self.assertIsNone(service.get_profile()['target'])
        self.assertNotEqual(service.get_profile()['profile']['version'], state['profile']['version'])

    def test_inflight_results_and_old_unaccepted_proposals_cannot_cross_a_scope_change(self):
        self.onboard()
        recipe = recommend({'meal_type': 'dinner'})['items'][0]
        chat_id = new_chat()['id']
        response = {'reply': '米饭', 'proposal': {'meal_type': 'dinner', 'items': [
            {'name': '米饭', 'grams': 100, 'kcal': 116, 'allergens': []}]}}
        with patch('app.application.recommendation.chat.invoke', return_value=response):
            send_message(chat_id, '吃什么')
        self.confirm(target_eligibility='special_condition')
        for action in (lambda: accept(recipe['id']), lambda: accept_proposal(chat_id)):
            with self.assertRaises(ApiError) as excluded:
                action()
            self.assertEqual(excluded.exception.code, 'TARGET_NOT_APPLICABLE')
        self.confirm(target_eligibility='eligible')
        def change_scope(*args, **kwargs):
            self.confirm(target_eligibility='pregnancy_lactation')
            return {'reply': 'late'}
        with patch('app.application.recommendation.chat.invoke', side_effect=change_scope):
            with self.assertRaises(ApiError) as late:
                send_message(chat_id, '更换建议')
        self.assertEqual(late.exception.code, 'VERSION_CONFLICT')
        with connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM meals').fetchone()[0], 0)

    def test_reenable_failure_rolls_back_scope_and_export_and_erasure_include_the_setting(self):
        self.onboard()
        stopped = self.confirm(target_eligibility='special_condition')
        body = self.body(target_eligibility='eligible')
        preview = metabolism.preview(body)
        with patch('app.application.profile.metabolism._persist_target', side_effect=RuntimeError('disk failure')):
            with self.assertRaises(RuntimeError):
                metabolism.update(body | {'preview_fingerprint': preview['input_fingerprint']})
        self.assertEqual(service.get_profile(), stopped)
        exported = export_data('profile')['tables']
        self.assertEqual(exported['profiles'][0]['target_eligibility'], 'special_condition')
        self.assertIsNotNone(exported['nutrition_targets'][0]['suspended_at'])
        delete_data('profile', 'DELETE_PROFILE')
        self.assertEqual(service.get_profile()['metabolism']['target_eligibility'], 'unknown')
        self.assertIsNone(service.get_profile()['metabolism']['target_eligibility_checked_at'])

    def test_upgrade_requires_new_confirmation_without_rewriting_saved_calculations(self):
        legacy = Path(self.temp.name) / 'legacy-migrations'
        legacy.mkdir()
        for migration in database.MIGRATIONS.glob('*.sql'):
            if migration.name < '026':
                shutil.copyfile(migration, legacy / migration.name)
        with patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'legacy.sqlite3')}):
            with patch.object(database, 'MIGRATIONS', legacy):
                migrate()
                # Populate the legacy schema directly below; do not run a newer catalogue seeder.
                with connect() as db:
                    db.execute('''INSERT INTO nutrition_targets(id,user_id,effective_from,kcal,bmr_kcal,tdee_kcal,
                        carb_g,protein_g,fat_g,algorithm_version,input_snapshot_json) VALUES
                        ('legacy','local-user','2020-01-01',1800,1600,2200,225,110,53,'legacy','{"age":28}')''')
            migrate()
            state = service.get_profile()
            self.assertEqual(state['metabolism']['target_eligibility'], 'unknown')
            self.assertIsNone(state['target'])
            self.assertTrue(day_summary('2020-01-01')['has_target'])
            with connect() as db:
                old = db.execute("SELECT * FROM nutrition_targets WHERE id='legacy'").fetchone()
                self.assertEqual((old['kcal'], old['algorithm_version'], json.loads(old['input_snapshot_json'])),
                                 (1800, 'legacy', {'age': 28}))
                self.assertIsNotNone(old['suspended_at'])
