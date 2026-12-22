import os
import shutil
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from app.application.analytics.service import day_summary, energy_series
from app.application.fitness.device import connect_device, import_samples
from tests.workout_fixture import save_workout as create_workout
from app.application.profile import metabolism, service
from app.application.profile.privacy import delete_data, export_data
from app.infrastructure.db import database
from app.infrastructure.db.database import connect, migrate
from app.infrastructure.db.seed import seed
from app.shared.errors import ApiError
from app.shared.util import today
from tests.profile_fixture import confirm_nutrition_scope


class ActivityProfileTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'activity.sqlite3')})
        self.environment.start()
        migrate()
        seed()
        confirm_nutrition_scope('1998-01-01')
        settings = service.get_profile()['metabolism']
        body = {key: settings[key] for key in ('version', 'bmr_method', 'manual_bmr_kcal',
                                              'activity_factor_override', 'locked_fields', 'target_eligibility')}
        body.update({'bmr_method': 'manual', 'manual_bmr_kcal': 1600, 'activity_factor_override': 1.5})
        proposal = metabolism.preview(body)
        metabolism.update(body | {'preview_fingerprint': proposal['input_fingerprint']})
        goal = service.preview_goal({'goal_type': 'maintenance'})
        service.set_goal({'goal_type': 'maintenance', 'preview_fingerprint': goal['input_fingerprint']})

    def tearDown(self):
        self.environment.stop()
        self.temp.cleanup()

    def update(self, **changes):
        return service.update_profile({'version': service.get_profile()['profile']['version']} | changes)

    def test_missing_context_remains_unknown_and_identical_values_do_not_invent_a_source(self):
        before = service.get_profile()
        profile = before['profile']
        self.assertIsNone(profile['occupation_activity'])
        self.assertIsNone(profile['average_steps_per_day'])
        self.assertIsNone(profile['activity_profile_source'])
        self.assertIsNone(profile['activity_profile_updated_at'])
        saved = self.update(display_name='只改昵称', activity_level=profile['activity_level'],
                            occupation_activity=None, average_steps_per_day=None)['profile']
        self.assertEqual(saved['activity_profile_version'], profile['activity_profile_version'])
        self.assertIsNone(saved['activity_profile_updated_at'])
        self.assertIsNone(saved['activity_profile_source'])

    def test_context_is_versioned_with_target_inputs_and_unrelated_edits_keep_its_provenance(self):
        original = service.get_profile()
        with connect() as db:
            original_snapshot = db.execute('SELECT input_snapshot_json FROM nutrition_targets WHERE id=?',
                                           (original['target']['id'],)).fetchone()[0]
        saved = self.update(activity_level='moderate', occupation_activity='walking', average_steps_per_day=7500)
        profile, inputs = saved['profile'], saved['target']['inputs']
        self.assertEqual(profile['activity_profile_source'], 'user_reported')
        self.assertIsNotNone(profile['activity_profile_updated_at'])
        self.assertNotEqual(profile['activity_profile_version'], original['profile']['activity_profile_version'])
        for key in ('activity_level', 'occupation_activity', 'average_steps_per_day', 'activity_profile_source',
                    'activity_profile_updated_at', 'activity_profile_version'):
            self.assertEqual(inputs[key], profile[key])
        self.assertEqual(inputs['activity_factor'], 1.5)
        self.assertEqual(saved['target']['tdee_kcal'], 2400)
        self.assertEqual(saved['target']['profile_version'], profile['profile_version'])
        renamed = self.update(display_name='new name')['profile']
        for key in ('occupation_activity', 'average_steps_per_day', 'activity_profile_source',
                    'activity_profile_updated_at', 'activity_profile_version'):
            self.assertEqual(renamed[key], profile[key])
        with connect() as db:
            self.assertEqual(db.execute('SELECT input_snapshot_json FROM nutrition_targets WHERE id=?',
                                        (original['target']['id'],)).fetchone()[0], original_snapshot)

    def test_zero_is_recorded_and_nullable_context_can_be_explicitly_cleared(self):
        profile = self.update(occupation_activity='seated', average_steps_per_day=0.0)['profile']
        self.assertIs(type(profile['average_steps_per_day']), int)
        self.assertEqual(profile['average_steps_per_day'], 0)
        changed = self.update(occupation_activity=None, average_steps_per_day=None)
        self.assertIsNone(changed['profile']['occupation_activity'])
        self.assertIsNone(changed['profile']['average_steps_per_day'])
        self.assertNotEqual(changed['profile']['activity_profile_version'], profile['activity_profile_version'])
        self.assertIsNone(changed['target']['inputs']['average_steps_per_day'])

    def test_invalid_context_or_unknown_request_fields_never_write(self):
        before = service.get_profile()
        for changes in ({'occupation_activity': 'unsupported'}, {'occupation_activity': []}, {'occupation_activity': True},
                        {'average_steps_per_day': True}, {'average_steps_per_day': '8000'},
                        {'average_steps_per_day': -1}, {'average_steps_per_day': 1000001},
                        {'average_steps_per_day': 1.5}, {'average_steps_per_day': float('nan')},
                        {'average_steps_per_day': float('inf')}, {'average_steps': 8000},
                        {'activity_profile_source': 'device'}):
            with self.subTest(changes=changes), self.assertRaises(ApiError):
                service.update_profile({'version': before['profile']['version']} | changes)
        self.assertEqual(service.get_profile(), before)

    def test_concurrent_context_updates_cannot_mix_fields_or_overwrite_a_newer_version(self):
        before = service.get_profile()
        barrier = threading.Barrier(2)
        def update(options):
            barrier.wait(timeout=5)
            try:
                return service.update_profile({'version': before['profile']['version']} | options)
            except ApiError as error:
                return error.status
        pairs = [{'occupation_activity': 'walking', 'average_steps_per_day': 8000},
                 {'occupation_activity': 'seated', 'average_steps_per_day': 3000}]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(update, pairs))
        self.assertEqual(results.count(409), 1)
        saved = service.get_profile()
        self.assertIn({key: saved['profile'][key] for key in pairs[0]}, pairs)
        for key in pairs[0]:
            self.assertEqual(saved['target']['inputs'][key], saved['profile'][key])

    def test_unchanged_numeric_tdee_does_not_allow_a_stale_goal_or_agent_context(self):
        before = service.get_profile()
        body = {'goal_type': 'muscle_gain'}
        proposal = service.preview_goal(body)
        saved = self.update(occupation_activity='mixed', average_steps_per_day=9000)
        self.assertEqual(saved['target']['tdee_kcal'], before['target']['tdee_kcal'])
        with self.assertRaises(ApiError) as goal:
            service.set_goal(body | {'preview_fingerprint': proposal['input_fingerprint']})
        self.assertEqual(goal.exception.status, 409)
        with connect() as db, self.assertRaises(ApiError) as agent:
            service.check_profile_context(db, before)
        self.assertEqual(agent.exception.status, 409)
        self.assertEqual(service.get_profile()['goal']['id'], before['goal']['id'])

    def test_self_reported_steps_are_not_live_steps_or_an_extra_energy_allowance(self):
        day = today()
        self.assertEqual(energy_series(day, day)['series'][0]['expenditure_kcal'], 2400)
        saved = self.update(occupation_activity='physical', average_steps_per_day=15000)
        self.assertEqual(saved['profile']['activity_level'], 'light')
        self.assertEqual(day_summary(day)['energy']['total_expenditure_kcal'], 2400)
        create_workout({'local_date': day, 'workout_type': 'walking', 'minutes': 30, 'kcal': 300,
                        'start_at': day + 'T08:00:00+08:00', 'end_at': day + 'T08:30:00+08:00'})
        first = day_summary(day)['energy']
        self.assertEqual((first['activity_kcal'], first['activity_adjustment_kcal'], first['remaining_kcal']), (300, 0, 2400))
        create_workout({'local_date': day, 'workout_type': 'walking', 'minutes': 60, 'kcal': 700,
                        'start_at': day + 'T09:00:00+08:00', 'end_at': day + 'T10:00:00+08:00'})
        active = day_summary(day)['energy']
        self.assertEqual((active['activity_kcal'], active['activity_adjustment_kcal'], active['remaining_kcal']), (1000, 200, 2600))
        device = connect_device({'provider': 'health_connect'})
        import_samples(device['id'], {'samples': [
            {'external_id': 'today-steps', 'sample_type': 'steps', 'local_date': day, 'value': 5000}]})
        summary = day_summary(day)
        self.assertEqual(summary['steps'], 5000)
        self.assertEqual(summary['energy'], active)
        self.assertEqual(service.get_profile()['profile']['average_steps_per_day'], 15000)
        cold = energy_series(day, day)
        self.assertEqual(cold['series'][0]['expenditure_kcal'], 2600)
        self.assertEqual(energy_series(day, day), cold)

    def test_target_failure_rolls_back_context_and_its_provenance(self):
        before = service.get_profile()
        with patch('app.application.profile.service._persist_target', side_effect=RuntimeError('disk failure')):
            with self.assertRaises(RuntimeError):
                self.update(occupation_activity='walking', average_steps_per_day=8000)
        self.assertEqual(service.get_profile(), before)

    def test_export_and_profile_erasure_cover_activity_context_without_fabricating_zero(self):
        saved = self.update(occupation_activity='standing', average_steps_per_day=4500)
        exported = export_data('profile')['tables']['profiles'][0]
        self.assertEqual(exported['occupation_activity'], 'standing')
        self.assertEqual(exported['average_steps_per_day'], 4500)
        self.assertEqual(exported['activity_profile_source'], 'user_reported')
        delete_data('fitness', 'DELETE_FITNESS')
        self.assertEqual(service.get_profile()['profile']['average_steps_per_day'], 4500)
        delete_data('profile', 'DELETE_PROFILE')
        current = service.get_profile()['profile']
        for key in ('occupation_activity', 'average_steps_per_day', 'activity_profile_source', 'activity_profile_updated_at'):
            self.assertIsNone(current[key])
        self.assertNotEqual(current['activity_profile_version'], saved['profile']['activity_profile_version'])

    def test_upgrade_preserves_existing_level_and_target_without_inventing_context(self):
        legacy = Path(self.temp.name) / 'old-migrations'
        legacy.mkdir()
        for migration in database.MIGRATIONS.glob('*.sql'):
            if migration.name < '030':
                shutil.copyfile(migration, legacy / migration.name)
        with patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'legacy.sqlite3')}):
            with patch.object(database, 'MIGRATIONS', legacy):
                migrate()
                # Populate the legacy schema directly below; do not run a newer catalogue seeder.
                with connect() as db:
                    db.execute("UPDATE profiles SET activity_level='high'")
                    db.execute('''INSERT INTO nutrition_targets(id,user_id,effective_from,kcal,bmr_kcal,tdee_kcal,
                        carb_g,protein_g,fat_g,algorithm_version,input_snapshot_json) VALUES
                        ('old','local-user','2026-01-01',2000,1600,2400,250,125,55.6,'legacy','{"activity_level":"high"}')''')
                    target = dict(db.execute("SELECT * FROM nutrition_targets WHERE id='old'").fetchone())
            migrate()
            current = service.get_profile()['profile']
            self.assertEqual(current['activity_level'], 'high')
            self.assertIsNone(current['average_steps_per_day'])
            self.assertIsNone(current['occupation_activity'])
            self.assertIsNone(current['activity_profile_source'])
            self.assertIsNone(current['activity_profile_updated_at'])
            with connect() as db:
                self.assertEqual(dict(db.execute("SELECT * FROM nutrition_targets WHERE id='old'").fetchone()), target)
