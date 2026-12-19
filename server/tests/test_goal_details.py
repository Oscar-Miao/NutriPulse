import os
import shutil
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from app.application.profile import metabolism, service
from app.application.profile.privacy import delete_data, export_data
from app.infrastructure.db import database
from app.infrastructure.db.database import connect, migrate
from app.infrastructure.db.seed import seed
from app.shared.errors import ApiError
from app.shared.util import today
from tests.profile_fixture import confirm_nutrition_scope


class GoalDetailsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'goals.sqlite3')})
        self.environment.start()
        migrate()
        seed()
        confirm_nutrition_scope('1998-01-01')
        self.configure(bmr_method='manual', manual_bmr_kcal=1600, activity_factor_override=1.5)
        self.deadline = (date.fromisoformat(today()) + timedelta(days=90)).isoformat()

    def tearDown(self):
        self.environment.stop()
        self.temp.cleanup()

    def configure(self, **changes):
        settings = service.get_profile()['metabolism']
        body = {key: settings[key] for key in ('version', 'bmr_method', 'manual_bmr_kcal',
                                              'activity_factor_override', 'locked_fields', 'target_eligibility')}
        body.update(changes)
        preview = metabolism.preview(body)
        return metabolism.update(body | {'preview_fingerprint': preview['input_fingerprint']})

    def adopt(self, **options):
        preview = service.preview_goal(options)
        return service.set_goal(options | {'preview_fingerprint': preview['input_fingerprint']})

    def test_preview_is_read_only_and_custom_details_are_part_of_the_saved_snapshot(self):
        original = self.adopt(goal_type='maintenance')
        body = {'goal_type': 'fat_loss', 'target_weight_kg': 66.75, 'target_date': self.deadline,
                'calorie_adjustment_override': -321.25}
        proposal = service.preview_goal(body)
        self.assertEqual(service.get_profile(), original)
        self.assertEqual(proposal['warnings'], [])
        self.assertEqual(proposal['proposed_target']['target_kcal'], 2079)
        changed = service.set_goal(body | {'preview_fingerprint': proposal['input_fingerprint']})
        self.assertEqual(changed['goal']['target_date'], self.deadline)
        self.assertEqual(changed['goal']['target_weight_kg'], 66.75)
        self.assertEqual(changed['goal']['calorie_adjustment_override'], -321.25)
        self.assertEqual(changed['goal']['calorie_adjustment'], -321.25)
        self.assertEqual(changed['target']['inputs']['goal_target_date'], self.deadline)
        self.assertEqual(changed['target']['inputs']['goal_target_weight_kg'], 66.75)
        self.assertTrue(changed['target']['inputs']['custom_calorie_adjustment'])
        self.assertIn('goal-adjustment-v1', changed['target']['algorithm_version'])
        with connect() as db:
            old = db.execute('SELECT input_snapshot_json,kcal FROM nutrition_targets WHERE id=?', (original['target']['id'],)).fetchone()
            self.assertEqual(old['kcal'], original['target']['kcal'])
            self.assertNotIn(self.deadline, old['input_snapshot_json'])
            self.assertEqual(db.execute('SELECT status FROM goals WHERE id=?', (original['goal']['id'],)).fetchone()[0], 'ENDED')

    def test_changing_any_reviewed_detail_requires_a_new_preview(self):
        body = {'goal_type': 'fat_loss', 'target_weight_kg': 65, 'target_date': self.deadline,
                'calorie_adjustment_override': -400}
        proposal = service.preview_goal(body)
        for changes in ({'target_weight_kg': 64.5}, {'target_date': None},
                        {'calorie_adjustment_override': -450}, {'calorie_adjustment_override': None}):
            with self.subTest(changes=changes), self.assertRaises(ApiError) as conflict:
                service.set_goal(body | changes | {'preview_fingerprint': proposal['input_fingerprint']})
            self.assertEqual(conflict.exception.status, 409)
        self.assertIsNone(service.get_profile()['goal'])

    def test_invalid_values_and_past_dates_are_rejected_at_the_boundary(self):
        before = service.get_profile()
        yesterday = (date.fromisoformat(today()) - timedelta(days=1)).isoformat()
        for changes in ({'target_date': '2026-02-30'}, {'target_date': 20261201}, {'target_date': yesterday},
                        {'target_weight_kg': True}, {'target_weight_kg': '65'},
                        {'calorie_adjustment_override': True}, {'calorie_adjustment_override': '-400'},
                        {'calorie_adjustment_override': float('nan')}, {'calorie_adjustment_override': float('inf')},
                        {'calorie_adjustment_override': -1_000_001}, {'calorie_adjustment': -500}):
            with self.subTest(changes=changes), self.assertRaises(ApiError):
                service.preview_goal({'goal_type': 'fat_loss'} | changes)
        self.assertEqual(service.get_profile(), before)

    def test_target_date_uses_profile_timezone_and_midnight_invalidates_a_preview(self):
        with connect() as db:
            db.execute("UPDATE users SET timezone='America/Los_Angeles'")
        local_day = today('America/Los_Angeles')
        body = {'goal_type': 'maintenance', 'target_date': local_day}
        with patch('app.application.profile.service.today', return_value=local_day) as day:
            proposal = service.preview_goal(body)
            day.assert_called_with('America/Los_Angeles')
        next_day = (date.fromisoformat(local_day) + timedelta(days=1)).isoformat()
        with patch('app.application.profile.service.today', return_value=next_day):
            with self.assertRaises(ApiError) as conflict:
                service.set_goal(body | {'preview_fingerprint': proposal['input_fingerprint']})
        self.assertEqual(conflict.exception.status, 409)
        self.assertIsNone(service.get_profile()['goal'])

    def test_automatic_adjustments_and_explicit_zero_are_distinct(self):
        for goal_type, adjustment in (('fat_loss', -400), ('muscle_gain', 250), ('maintenance', 0), ('recovery', 0)):
            state = self.adopt(goal_type=goal_type)
            self.assertEqual(state['target']['kcal'], 2400 + adjustment)
            self.assertEqual(state['goal']['calorie_adjustment'], adjustment)
            self.assertIsNone(state['goal']['calorie_adjustment_override'])
            self.assertFalse(state['target']['inputs']['custom_calorie_adjustment'])
        proposal = service.preview_goal({'goal_type': 'fat_loss', 'calorie_adjustment_override': 0})
        self.assertTrue(proposal['warnings'])
        state = self.adopt(goal_type='fat_loss', calorie_adjustment_override=0)
        self.assertEqual(state['target']['kcal'], 2400)
        self.assertEqual(state['goal']['calorie_adjustment_override'], 0)
        self.assertTrue(state['target']['inputs']['custom_calorie_adjustment'])

    def test_nutrient_locks_take_precedence_without_changing_the_requested_adjustment(self):
        self.configure(locked_fields={'kcal': 1800.5})
        body = {'goal_type': 'fat_loss', 'target_date': self.deadline, 'calorie_adjustment_override': -700.25}
        proposal = service.preview_goal(body)
        self.assertEqual(len(proposal['warnings']), 2)
        state = self.adopt(**body)
        self.assertEqual(state['target']['kcal'], 1800.5)
        changed = self.configure(activity_factor_override=1.6)
        self.assertEqual(changed['target']['kcal'], 1800.5)
        self.assertEqual(changed['target']['inputs']['calorie_adjustment_kcal'], -700.25)
        self.assertEqual(changed['target']['inputs']['goal_target_date'], self.deadline)

    def test_existing_product_floor_is_disclosed_and_original_adjustment_is_kept(self):
        body = {'goal_type': 'fat_loss', 'calorie_adjustment_override': -1500.5}
        proposal = service.preview_goal(body)
        self.assertTrue(proposal['proposed_target']['automatic_floor_applied'])
        self.assertTrue(any('1200' in warning for warning in proposal['warnings']))
        state = self.adopt(**body)
        self.assertEqual(state['target']['kcal'], 1200)
        self.assertEqual(state['goal']['calorie_adjustment_override'], -1500.5)

    def test_passing_a_planning_date_does_not_end_or_block_recalculation_of_the_existing_goal(self):
        state = self.adopt(goal_type='fat_loss', target_date=today(), calorie_adjustment_override=-350.5)
        next_day = (date.fromisoformat(today()) + timedelta(days=1)).isoformat()
        with patch('app.application.profile.service.today', return_value=next_day):
            updated = self.configure(manual_bmr_kcal=1700)
        self.assertEqual(updated['goal']['id'], state['goal']['id'])
        self.assertEqual(updated['goal']['status'], 'ACTIVE')
        self.assertEqual(updated['target']['inputs']['goal_target_date'], state['goal']['target_date'])
        self.assertEqual(updated['target']['inputs']['calorie_adjustment_kcal'], -350.5)
        self.assertEqual(updated['target']['kcal'], 2200)

    def test_goal_details_are_exported_erased_and_old_agent_context_is_rejected_without_a_target(self):
        state = self.adopt(goal_type='maintenance', target_date=self.deadline, calorie_adjustment_override=100)
        row = export_data('profile')['tables']['goals'][0]
        self.assertEqual((row['target_date'], row['calorie_adjustment_override']), (self.deadline, 100))
        delete_data('profile', 'DELETE_PROFILE')
        self.assertEqual(export_data('profile')['tables']['goals'], [])
        confirm_nutrition_scope('1998-01-01')
        before = self.adopt(goal_type='maintenance')
        self.assertIsNone(before['target'])
        self.adopt(goal_type='muscle_gain', target_date=self.deadline)
        with connect() as db, self.assertRaises(ApiError) as conflict:
            service.check_profile_context(db, before)
        self.assertEqual(conflict.exception.status, 409)

    def test_upgrade_keeps_existing_goal_and_target_inputs_without_inventing_manual_details(self):
        legacy = Path(self.temp.name) / 'old-migrations'
        legacy.mkdir()
        for migration in database.MIGRATIONS.glob('*.sql'):
            if migration.name < '029':
                shutil.copyfile(migration, legacy / migration.name)
        with patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'legacy.sqlite3')}):
            with patch.object(database, 'MIGRATIONS', legacy):
                migrate()
                # Populate the legacy schema directly below; do not run a newer catalogue seeder.
                with connect() as db:
                    db.execute("INSERT INTO goals(id,user_id,goal_type,start_date,target_weight_kg,calorie_adjustment) VALUES ('old','local-user','fat_loss','2026-01-01',65,0)")
                    db.execute('''INSERT INTO nutrition_targets(id,user_id,effective_from,kcal,bmr_kcal,tdee_kcal,
                        carb_g,protein_g,fat_g,algorithm_version,input_snapshot_json,goal_id)
                        VALUES ('old-target','local-user','2026-01-01',2000,1600,2400,
                                225,150,55.6,'legacy','{"legacy":true}','old')''')
                    old_target = dict(db.execute("SELECT * FROM nutrition_targets WHERE id='old-target'").fetchone())
            migrate()
            state = service.get_profile()
            self.assertEqual(state['goal']['calorie_adjustment'], 0)
            self.assertIsNone(state['goal']['calorie_adjustment_override'])
            self.assertIsNone(state['goal']['target_date'])
            self.assertEqual(state['goal']['target_weight_kg'], 65)
            with connect() as db:
                self.assertEqual(dict(db.execute("SELECT * FROM nutrition_targets WHERE id='old-target'").fetchone()), old_target)
