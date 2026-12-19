import os
import shutil
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from app.application.fitness import service
from app.application.fitness.device import connect_device, import_samples, disconnect
from app.application.profile.privacy import delete_data, export_data
from app.application.profile.service import get_profile
from app.infrastructure.db.database import connect, migrate
from app.infrastructure.db import database
from app.infrastructure.db.seed import seed
from app.shared.errors import ApiError
from app.shared.util import today
from tests.profile_fixture import save_measurement


class WorkoutRequestTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'workout.sqlite3')})
        self.environment.start()
        migrate()
        seed()

    def tearDown(self):
        self.environment.stop()
        self.temp.cleanup()

    def body(self, **values):
        return {'version': service.workout_context()['version'], 'local_date': today(),
                'workout_type': 'walking', 'minutes': 10, 'kcal': 100} | values

    def assert_conflict(self, callback):
        with self.assertRaises(ApiError) as caught:
            callback()
        self.assertEqual((caught.exception.code, caught.exception.status), ('VERSION_CONFLICT', 409))

    def test_key_and_privacy_version_are_required_at_boundary(self):
        for body, key in ((self.body(), None), (self.body(), ''), (self.body(), 'bad key'),
                          (self.body(version=None), 'missing-version'), (self.body(version='1'), 'bad-version')):
            with self.subTest(body=body, key=key), self.assertRaises(ApiError) as caught:
                service.create_workout(body, key)
            self.assertEqual(caught.exception.code, 'VALIDATION_ERROR')
        self.assertEqual(service.list_workouts(today()), [])

    def test_retry_requires_same_body_and_ignores_object_key_order(self):
        body = self.body()
        first = service.create_workout(body, 'same-request')
        retry = service.create_workout(dict(reversed(list(body.items()))), 'same-request')
        self.assertEqual(first, retry)
        for change in ({'kcal': 999}, {'minutes': 30}, {'intensity': 'high'}, {'sets': []}):
            self.assert_conflict(lambda: service.create_workout(body | change, 'same-request'))
        self.assertEqual(len(service.list_workouts(today())), 1)

    def test_concurrent_retries_commit_one_ledger_entry_and_outbox_event(self):
        body = self.body()
        with ThreadPoolExecutor(max_workers=6) as pool:
            rows = list(pool.map(lambda _: service.create_workout(body, 'concurrent'), range(12)))
        self.assertEqual(len({row['id'] for row in rows}), 1)
        with connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM outbox_events WHERE event_type='WorkoutCompleted'").fetchone()[0], 1)

    def test_erasure_fences_original_request_before_duplicate_lookup(self):
        for category in ('profile', 'fitness', 'diet', 'agent', 'all'):
            with self.subTest(category=category):
                body = self.body()
                first = service.create_workout(body, 'before-' + category)
                delete_data(category, 'DELETE_' + category.upper())
                self.assert_conflict(lambda: service.create_workout(body, 'before-' + category))
                self.assert_conflict(lambda: service.create_workout(body, 'new-key-' + category))
                current = service.list_workouts(today())
                self.assertEqual(any(row['id'] == first['id'] for row in current), category not in ('fitness', 'all'))
                service.create_workout(self.body(), 'explicit-new-' + category)

    def test_no_weight_requires_manual_calories_without_fabricated_estimate(self):
        for callback in (lambda: service.estimate_workout({'workout_type': 'walking', 'minutes': 10}),
                         lambda: service.create_workout(self.body(kcal=None), 'no-weight')):
            with self.assertRaises(ApiError) as caught:
                callback()
            self.assertIn('体重', caught.exception.message)
        self.assertEqual(service.list_workouts(today()), [])
        manual = service.create_workout(self.body(), 'manual')
        self.assertIsNone(manual['calculation_inputs'])
        self.assertIsNone(manual['met_value'])

    def test_estimated_inputs_are_frozen_and_retry_does_not_recalculate(self):
        stamp = datetime.now(timezone.utc)
        measurement = save_measurement({'version': get_profile()['measurements_version'], 'weight_kg': 60,
                                        'measured_at': (stamp - timedelta(minutes=2)).isoformat()})
        body = self.body(kcal=None)
        first = service.create_workout(body, 'estimate')
        self.assertEqual(first['calculation_inputs']['weight_kg'], 60)
        self.assertEqual(first['calculation_inputs']['measurement_id'], measurement['measurement']['id'])
        save_measurement({'version': get_profile()['measurements_version'], 'weight_kg': 80,
                          'measured_at': (stamp - timedelta(minutes=1)).isoformat()})
        self.assertEqual(service.create_workout(body, 'estimate'), first)
        second = service.create_workout(self.body(kcal=None), 'new-estimate')
        self.assertEqual(second['calculation_inputs']['weight_kg'], 80)
        self.assertGreater(second['kcal'], first['kcal'])
        self.assertEqual(export_data('fitness')['tables']['workout_sessions'][0]['calculation_inputs']['weight_kg'], 60)
        delete_data('profile', 'DELETE_PROFILE')
        self.assertTrue(all(row['calculation_inputs'] is None for row in service.list_workouts(today())))
        self.assertEqual(service.get_workout(first['id'])['kcal'], first['kcal'])

    def test_stale_prescription_rejects_even_when_exercise_names_still_match(self):
        service.enroll('PLAN-03', today())
        session = service.active_plan(today())['today_session']
        body = self.body(workout_type='strength', plan_session_id=session['id'],
                         session_version=session['session_version'],
                         sets=[{'exercise_name': '卧推', 'reps': 8, 'set_no': 1}])
        changed = service.replace_plan_exercise(session['id'], {
            'index': 0, 'replacement': '卧推 5×10', 'reason': '合成处方审核'})
        self.assertNotEqual(changed['session_version'], session['session_version'])
        self.assert_conflict(lambda: service.create_workout(body, 'stale-prescription'))
        self.assertEqual(service.list_workouts(today()), [])
        self.assertEqual(service.active_plan(today())['today_session']['status'], 'SCHEDULED')
        fresh = body | {'session_version': changed['session_version']}
        saved = service.create_workout(fresh, 'reviewed-prescription')
        self.assertEqual(service.create_workout(fresh, 'reviewed-prescription')['id'], saved['id'])
        self.assertEqual(service.active_plan(today())['today_session']['status'], 'PARTIAL')

    def test_legacy_entry_has_unknown_evidence_and_cannot_claim_safe_retry(self):
        body = self.body()
        saved = service.create_workout(body, 'legacy')
        with connect() as db:
            db.execute('UPDATE workout_sessions SET request_hash=NULL,calculation_inputs_json=NULL WHERE id=?', (saved['id'],))
        self.assertIsNone(service.get_workout(saved['id'])['calculation_inputs'])
        self.assert_conflict(lambda: service.create_workout(body, 'legacy'))

    def test_boolean_and_duplicate_set_numbers_are_rejected_without_partial_writes(self):
        for sets in ([{'exercise_name': '卧推', 'reps': 8, 'completed': 'false'}],
                     [{'exercise_name': '卧推', 'reps': 8, 'set_no': 1}] * 2,
                     [{'exercise_name': '卧推', 'reps': True}]):
            with self.subTest(sets=sets), self.assertRaises(ApiError) as caught:
                service.create_workout(self.body(sets=sets), 'bad-sets')
            self.assertEqual(caught.exception.code, 'VALIDATION_ERROR')
        self.assertEqual(service.list_workouts(today()), [])

    def test_device_history_erasure_removes_only_its_frozen_weight_copy(self):
        stamp = datetime.now(timezone.utc)
        save_measurement({'version': get_profile()['measurements_version'], 'weight_kg': 60,
                          'measured_at': (stamp - timedelta(minutes=2)).isoformat()})
        manual_source = service.create_workout(self.body(kcal=None), 'manual-source')
        connection = connect_device({'provider': 'health_connect'})
        import_samples(connection['id'], {'samples': [{'external_id': 'synthetic-weight',
            'sample_type': 'body_weight', 'local_date': today(), 'value': 70,
            'start_at': (stamp - timedelta(minutes=1)).isoformat()}]})
        device_source = service.create_workout(self.body(kcal=None), 'device-source')
        self.assertEqual(device_source['calculation_inputs']['weight_kg'], 70)
        disconnect(connection['id'], delete_history=False)
        self.assertIsNotNone(service.get_workout(device_source['id'])['calculation_inputs'])
        disconnect(connection['id'], delete_history=True)
        self.assertIsNone(service.get_workout(device_source['id'])['calculation_inputs'])
        self.assertEqual(service.get_workout(device_source['id'])['kcal'], device_source['kcal'])
        self.assertEqual(service.get_workout(manual_source['id'])['calculation_inputs']['weight_kg'], 60)

    def test_upgrade_keeps_legacy_workout_without_inventing_request_or_weight_evidence(self):
        old = Path(self.temp.name) / 'old-migrations'
        old.mkdir()
        for migration in database.MIGRATIONS.glob('*.sql'):
            if migration.name < '036':
                shutil.copyfile(migration, old / migration.name)
        with patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'old.sqlite3')}):
            with patch.object(database, 'MIGRATIONS', old):
                migrate()
                with connect() as db:
                    db.execute('''INSERT INTO workout_sessions(id,user_id,local_date,start_at,workout_type,
                        minutes,kcal,idempotency_key) VALUES ('legacy','local-user',?,'2026-01-01T00:00:00Z',
                        'walking',10,123,'legacy-key')''', (today(),))
            migrate()
            workout = service.get_workout('legacy')
            self.assertEqual(workout['kcal'], 123)
            self.assertIsNone(workout['calculation_inputs'])
            self.assert_conflict(lambda: service.create_workout(self.body(), 'legacy-key'))
