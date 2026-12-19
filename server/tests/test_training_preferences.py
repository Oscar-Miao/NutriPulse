import json
import os
import shutil
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from app.application.fitness import service as fitness
from app.application.profile import provenance, service
from app.application.profile.privacy import delete_data, deletion_preview, export_data
from app.infrastructure.db import database
from app.infrastructure.db.database import connect, migrate
from app.infrastructure.db.seed import seed
from app.shared.errors import ApiError
from app.shared.util import today
from tests.workout_fixture import save_workout


class TrainingPreferenceTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'training.sqlite3')})
        self.environment.start()
        migrate()
        seed()

    def tearDown(self):
        self.environment.stop()
        self.temp.cleanup()

    def update(self, **changes):
        return service.set_training_profile({'version': service.get_profile()['training']['version']} | changes)

    def configure(self, **changes):
        return self.update(goal_type='maintenance', level='beginner', days_per_week=7, session_minutes=120,
                           equipment=service.training_catalog()['equipment'], equipment_confirmed=True, **changes)

    def test_goal_is_independent_of_nutrition_and_new_fields_have_real_provenance(self):
        before = service.get_profile()
        saved = self.update(goal_type='strength', pain_notes=' 合成肩部提醒 ', liked_exercises=['卧推'], avoided_exercises=['深蹲'])
        self.assertIsNone(saved['goal'])
        self.assertEqual(saved['training']['goal_type'], 'strength')
        self.assertEqual(saved['training']['pain_notes'], '合成肩部提醒')
        self.assertEqual(saved['profile']['version'], before['profile']['version'])
        fields = {row['field']: row for row in provenance.current()['items']}
        for key in ('goal_type', 'pain_notes', 'liked_exercises', 'avoided_exercises'):
            self.assertEqual(fields['training.' + key]['metadata']['source'], 'manual')

    def test_boundaries_reject_invalid_goals_types_unknown_names_and_conflicting_preferences(self):
        before = service.get_profile()
        for changes in ({'goal_type': []}, {'goal_type': 'clinical_rehab'}, {'equipment_confirmed': 1},
                        {'pain_notes': True}, {'pain_notes': 'x' * 1001}, {'days_per_week': '3'},
                        {'equipment': ['不存在的器械']}, {'liked_exercises': ['不存在的动作']},
                        {'avoided_exercises': [True]}, {'liked_exercises': ['深蹲'], 'avoided_exercises': ['深蹲']},
                        {'unknown': 'value'}):
            with self.subTest(changes=changes), self.assertRaises(ApiError):
                self.update(**changes)
        self.assertEqual(service.get_profile(), before)

    def test_unknown_equipment_is_not_assumed_available_and_full_catalogue_stays_browsable(self):
        self.assertEqual(len(fitness.list_plans()), 6)
        self.assertEqual(fitness.list_plans(personal=True), [])
        self.assertTrue(all(any('确认' in text for text in row['profile_match']['reasons']) for row in fitness.list_plans()))
        self.configure()
        self.assertEqual([row['code'] for row in fitness.list_plans(personal=True)], ['PLAN-01'])

    def test_goal_level_days_duration_and_explicit_avoidance_affect_personal_filter(self):
        self.configure()
        self.update(days_per_week=2)
        self.assertEqual(fitness.list_plans(personal=True), [])
        self.update(days_per_week=7, session_minutes=20)
        self.assertEqual(fitness.list_plans(personal=True), [])
        self.update(session_minutes=120, avoided_exercises=['杯式深蹲'])
        self.assertEqual(fitness.list_plans(personal=True), [])
        plan = next(row for row in fitness.list_plans() if row['code'] == 'PLAN-01')
        self.assertEqual(plan['profile_match']['avoided_matches'], ['杯式深蹲'])
        self.update(avoided_exercises=[], goal_type='strength', level='advanced')
        self.assertEqual([row['code'] for row in fitness.list_plans(personal=True)], ['PLAN-05'])

    def test_likes_rank_literal_matches_and_pain_text_is_only_a_reminder(self):
        self.configure()
        self.update(goal_type=None, liked_exercises=['箱式深蹲'], pain_notes='合成膝部提示', limitations=['仅本人备注'])
        result = fitness.list_plans()
        self.assertEqual(result[0]['code'], 'PLAN-06')
        plan = next(row for row in result if row['code'] == 'PLAN-01')
        self.assertTrue(plan['profile_match']['matches'])
        self.assertEqual(plan['profile_match']['notes'], ['合成膝部提示', '仅本人备注'])
        self.assertEqual(plan['profile_match']['avoided_matches'], [])

    def test_stale_training_version_cannot_stop_the_active_plan_or_create_an_enrollment(self):
        state = self.configure()
        first = fitness.enroll('PLAN-01', today(), state['training']['version'])
        stale = state['training']['version']
        self.update(goal_type='strength')
        with self.assertRaises(ApiError) as conflict:
            fitness.enroll('PLAN-05', today(), stale)
        self.assertEqual(conflict.exception.status, 409)
        self.assertEqual(fitness.active_plan()['id'], first['id'])
        with connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM user_plan_enrollments').fetchone()[0], 1)

    def test_enrollment_snapshot_is_frozen_while_session_reminders_use_current_preferences(self):
        state = self.configure()
        self.update(pain_notes='启用时的合成提醒', liked_exercises=['墙面俯卧撑'])
        fitness.enroll('PLAN-01', today(), service.get_profile()['training']['version'])
        before = fitness.active_plan()['training_snapshot']
        self.update(pain_notes='最新合成提醒', liked_exercises=['坐站'])
        active = fitness.active_plan()
        self.assertEqual(active['training_snapshot'], before)
        self.assertEqual(active['current_training_context']['notes'], ['最新合成提醒'])
        self.assertEqual(active['today_session']['training_context']['notes'], ['最新合成提醒'])

    def test_official_alternatives_rank_likes_and_hide_explicitly_avoided_options(self):
        self.configure()
        self.update(liked_exercises=['墙面俯卧撑'], avoided_exercises=['坐站'])
        fitness.enroll('PLAN-01')
        suggestions = fitness.active_plan()['today_session']['replacement_suggestions']
        self.assertEqual(suggestions[0]['replacement_name'], '墙面俯卧撑')
        self.assertTrue(suggestions[0]['liked'])
        self.assertNotIn('坐站', {row['replacement_name'] for row in suggestions})
        self.assertTrue(all(row['source'] == 'official-template-alternative' for row in suggestions))

    def test_stale_replacement_keeps_original_template_and_saved_reason_is_traceable(self):
        self.configure()
        fitness.enroll('PLAN-01')
        session = fitness.active_plan()['today_session']
        version = session['training_context']['version']
        self.update(pain_notes='已变化的提示')
        body = {'index': 0, 'replacement': '坐站 3×10', 'reason': '本人明确选择', 'training_version': version}
        with self.assertRaises(ApiError) as stale:
            fitness.replace_plan_exercise(session['id'], body)
        self.assertEqual(stale.exception.status, 409)
        self.assertEqual(fitness.active_plan()['today_session']['replacements'], [])
        body['training_version'] = service.get_profile()['training']['version']
        result = fitness.replace_plan_exercise(session['id'], body)
        self.assertEqual(result['replacements'][0]['training_version'], body['training_version'])
        self.assertNotIn('pain_notes', result['replacements'][0])
        self.assertEqual(result['original_exercises'], session['original_exercises'])

    def test_profile_erasure_removes_training_snapshots_without_deleting_workout_ledger(self):
        self.configure()
        self.update(pain_notes='不能留存的合成伤痛提示')
        fitness.enroll('PLAN-01')
        workout = save_workout({'workout_type': 'walking', 'minutes': 10, 'kcal': 100})
        self.assertEqual(deletion_preview('profile')['counts']['user_plan_enrollments'], 1)
        self.assertTrue(export_data('profile')['tables']['user_plan_enrollments'])
        delete_data('profile', 'DELETE_PROFILE')
        active = fitness.active_plan()
        self.assertIsNone(active['training_snapshot'])
        self.assertIsNotNone(active['training_snapshot_cleared_at'])
        self.assertEqual(fitness.get_workout(workout['id'])['minutes'], 10)
        self.assertEqual(export_data('profile')['tables']['user_plan_enrollments'], [])
        self.assertNotIn('不能留存的合成伤痛提示', json.dumps(export_data('all'), ensure_ascii=False))

    def test_field_events_and_profile_update_roll_back_together(self):
        before = service.get_profile()
        with patch('app.application.profile.provenance.record_changes', side_effect=RuntimeError('disk failure')):
            with self.assertRaises(RuntimeError):
                self.update(pain_notes='未提交的提醒', goal_type='strength')
        self.assertEqual(service.get_profile(), before)

    def test_parallel_training_edits_commit_one_complete_configuration(self):
        version = service.get_profile()['training']['version']
        def update(value):
            try:
                return service.set_training_profile({'version': version, 'goal_type': value})
            except ApiError as failure:
                return failure.status
        with ThreadPoolExecutor(max_workers=2) as pool:
            result = list(pool.map(update, ['strength', 'maintenance']))
        self.assertEqual(result.count(409), 1)

    def test_upgrade_preserves_old_training_and_does_not_invent_enrollment_snapshot(self):
        old = Path(self.temp.name) / 'old'
        old.mkdir()
        for migration in database.MIGRATIONS.glob('*.sql'):
            if migration.name < '034': shutil.copyfile(migration, old / migration.name)
        with patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'old.sqlite3')}):
            with patch.object(database, 'MIGRATIONS', old):
                migrate()
                with connect() as db:
                    db.execute("UPDATE training_profiles SET equipment_json='[\"哑铃\"]',limitations_json='[\"旧提示\"]',days_per_week=4")
            migrate()
            training = service.get_profile()['training']
            self.assertEqual(training['equipment'], ['哑铃'])
            self.assertEqual(training['limitations'], ['旧提示'])
            self.assertFalse(training['equipment_confirmed'])
            self.assertIsNone(training['goal_type'])
            self.assertIsNone(training['pain_notes'])
            self.assertEqual(training['liked_exercises'], [])

    def test_seed_adds_match_metadata_to_existing_v2_templates_without_rewriting_days(self):
        with connect() as db:
            before = [tuple(row) for row in db.execute('SELECT * FROM plan_days ORDER BY id')]
            history = [tuple(row) for row in db.execute('SELECT * FROM official_plan_template_history ORDER BY plan_id,version,plan_day_id')]
            db.execute('''UPDATE training_plans SET training_goal=NULL,matching_level=NULL,
                required_equipment_json=NULL,matching_metadata_source=NULL''')
        seed()
        self.configure()
        plans = fitness.list_plans()
        self.assertEqual(len(plans), 6)
        self.assertTrue(all(row['profile_match']['source'] == 'official-template-requirements-v1' for row in plans))
        self.assertEqual([row['code'] for row in fitness.list_plans(personal=True)], ['PLAN-01'])
        with connect() as db:
            self.assertEqual([tuple(row) for row in db.execute('SELECT * FROM plan_days ORDER BY id')], before)
            self.assertEqual([tuple(row) for row in db.execute('SELECT * FROM official_plan_template_history ORDER BY plan_id,version,plan_day_id')], history)

    def test_seed_does_not_assign_official_match_metadata_to_a_different_plan_version(self):
        with connect() as db:
            db.execute("""UPDATE training_plans SET name='合成自定义计划',version=3,training_goal=NULL,
                matching_level=NULL,required_equipment_json=NULL,matching_metadata_source=NULL WHERE id='PLAN-01'""")
        seed()
        plan = next(row for row in fitness.list_plans() if row['code'] == 'PLAN-01')
        self.assertIsNone(plan['profile_match']['source'])
        self.assertFalse(plan['profile_match']['matches'])
        with connect() as db:
            db.execute("UPDATE training_plans SET version=2 WHERE id='PLAN-01'")
        seed()
        plan = next(row for row in fitness.list_plans() if row['code'] == 'PLAN-01')
        self.assertIsNone(plan['profile_match']['source'])

    def test_workout_estimate_uses_latest_instant_across_different_timezone_strings(self):
        with connect() as db:
            db.executemany('''INSERT INTO body_measurements(id,user_id,measured_at,weight_kg)
                VALUES (?,'local-user',?,?)''', [('later', '2026-01-01T23:00:00-08:00', 70), ('earlier', '2026-01-02T08:00:00+08:00', 80)])
        self.assertEqual(fitness.estimate_workout({'workout_type': 'walking', 'minutes': 10})['weight_kg'], 70)

    def test_parallel_enrollment_retries_use_one_schedule_and_reject_key_content_changes(self):
        version = self.configure()['training']['version']
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: fitness.enroll('PLAN-01', today(), version, 'same-request'), range(2)))
        self.assertEqual(results[0]['id'], results[1]['id'])
        with connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM user_plan_enrollments').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM plan_session_instances').fetchone()[0], 12)
        with self.assertRaises(ApiError) as conflict:
            fitness.enroll('PLAN-02', today(), version, 'same-request')
        self.assertEqual(conflict.exception.status, 409)

    def test_enrollment_retry_reports_stopped_state_and_cannot_recreate_after_erasure(self):
        version = self.configure()['training']['version']
        first = fitness.enroll('PLAN-01', today(), version, 'request')
        fitness.stop_active_plan()
        self.assertEqual(fitness.enroll('PLAN-01', today(), version, 'request')['status'], 'STOPPED')
        delete_data('fitness', 'DELETE_FITNESS')
        with self.assertRaises(ApiError) as erased:
            fitness.enroll('PLAN-01', today(), version, 'request')
        self.assertEqual(erased.exception.status, 409)
        self.assertIsNone(fitness.active_plan())
