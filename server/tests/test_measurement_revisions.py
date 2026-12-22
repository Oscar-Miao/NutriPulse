import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from app.application.analytics.service import body_composition_series
from app.application.fitness import device, service as fitness
from app.application.profile import service, provenance
from app.application.profile.privacy import export_data
from app.infrastructure.db import database
from app.infrastructure.db.database import connect, migrate
from app.infrastructure.db.seed import seed
from app.shared.util import new_id
from app.shared.errors import ApiError
from tests.device_fixture import source_origin
from tests.profile_fixture import confirm_nutrition_scope
from tests.workout_fixture import prepare_workout


class MeasurementRevisionTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'revisions.sqlite3')})
        self.environment.start()
        migrate()
        seed()
        self.connection = device.connect_device({'provider': 'health_connect'})['id']

    def tearDown(self):
        self.environment.stop()
        self.temp.cleanup()

    def sample(self, revision=1, value=70, **changes):
        return {'external_id': 'weight', 'sample_type': 'body_weight', 'local_date': '2020-01-10',
                'start_at': '2020-01-10T00:00:00.000000001Z', 'value': value,
                'source_metadata': source_origin(revision)} | changes

    def send(self, *samples):
        return device.import_samples(self.connection, {'samples': list(samples)})

    def rows(self):
        with connect() as db:
            return [dict(row) for row in db.execute('SELECT * FROM body_measurements ORDER BY rowid')]

    def test_weight_correction_appends_linked_projection_and_preserves_original_row(self):
        self.send(self.sample())
        original = self.rows()[0]
        self.send(self.sample(2, 72))
        rows = self.rows()
        self.assertEqual(rows[0], original)
        self.assertEqual(len(rows), 2)
        self.assertEqual((rows[1]['source_revision'], rows[1]['replaces_measurement_id']), (1, original['id']))
        self.assertNotEqual(rows[0]['weight_source_version_id'], rows[1]['weight_source_version_id'])
        self.assertEqual(service.get_profile()['measurement']['id'], rows[1]['id'])
        history = service.list_measurements()['items']
        self.assertEqual([row['revision_status'] for row in history], ['current', 'superseded'])
        self.assertEqual(history[1]['superseded_by'], rows[1]['id'])
        self.assertIsNone(history[1]['measurement_review'])

    def test_exact_retry_does_not_append_projection_or_reset_explicit_field_review(self):
        self.send(self.sample())
        fields = provenance.current()
        field = next(row for row in fields['items'] if row['field'] == 'measurement.weight_kg')
        provenance.review({'version': fields['version'], 'field': field['field'],
                           'field_version': field['metadata']['version'], 'action': 'review'})
        before = export_data('profile')['tables']
        with patch('app.application.fitness.device.utc_now', return_value='2030-01-01T00:00:00+00:00'):
            self.send(self.sample())
        after = export_data('profile')['tables']
        self.assertEqual(after['body_measurements'], before['body_measurements'])
        self.assertEqual([row for row in after['profile_field_events'] if row['measurement_id']],
                         [row for row in before['profile_field_events'] if row['measurement_id']])
        current = next(row for row in provenance.current()['items'] if row['field'] == field['field'])
        self.assertEqual(current['metadata']['verification'], 'user_reviewed')
        self.assertEqual(len(self.rows()), 1)

    def test_source_metadata_only_revision_gets_its_own_owner_without_rewriting_old_provenance(self):
        self.send(self.sample())
        old_row = self.rows()[0]
        with connect() as db:
            events = [dict(row) for row in db.execute('SELECT * FROM profile_field_events WHERE measurement_id=?', (old_row['id'],))]
        self.send(self.sample(2))
        self.assertEqual(len(self.rows()), 2)
        with connect() as db:
            unchanged = [dict(row) for row in db.execute('SELECT * FROM profile_field_events WHERE measurement_id=?', (old_row['id'],))]
        self.assertEqual(unchanged, events)
        self.assertEqual(self.rows()[0], old_row)

    def test_correcting_time_backwards_removes_obsolete_time_from_profile_met_and_trend(self):
        self.send(self.sample())
        self.send(self.sample(value=75, external_id='other', start_at='2020-01-09T00:00:00Z', local_date='2020-01-09',
                              source_metadata=source_origin(record='other')))
        self.send(self.sample(2, 69, start_at='2020-01-01T00:00:00Z', local_date='2020-01-01'))
        self.assertEqual(service.get_profile()['measurement']['weight_kg'], 75)
        self.assertEqual(fitness.estimate_workout({'workout_type': 'walking', 'minutes': 30})['weight_kg'], 75)
        trend = body_composition_series('2020-01-06', '2020-01-12')['series'][0]
        self.assertEqual(trend['weight_kg'], 75)
        self.assertEqual(len(self.rows()), 3)

    def test_revised_rows_are_excluded_from_entry_review_neighbors(self):
        self.send(self.sample())
        self.send(self.sample(2, 71))
        preview = service.preview_measurement({'version': service.list_measurements()['version'],
            'weight_kg': 72, 'measured_at': '2020-01-11T00:00:00Z'})
        weight = next(row for row in preview['review']['fields'] if row['field'] == 'weight_kg')
        self.assertEqual([row['value'] for row in weight['comparisons']], [71])
        self.assertEqual(weight['comparisons'][0]['measurement_id'], self.rows()[-1]['id'])

    def test_fat_arrival_and_correction_append_and_erasure_redacts_all_related_versions(self):
        self.send(self.sample())
        fat = self.sample(value=20, external_id='fat', sample_type='body_fat', source_metadata=source_origin(record='fat'))
        self.send(fat)
        second = self.rows()[1]
        self.send(fat | {'value': 22, 'source_metadata': source_origin(2, record='fat')})
        rows = self.rows()
        self.assertEqual([row['body_fat_pct'] for row in rows], [None, 20, 22])
        self.assertEqual(rows[1], second)
        self.assertEqual([row['source_revision'] for row in rows], [0, 1, 2])
        with connect() as db:
            db.execute("DELETE FROM device_samples WHERE external_id='fat'")
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])
        self.assertTrue(all(row['body_fat_pct'] is None and row['fat_source_version_id'] is None for row in self.rows()))
        self.assertEqual(service.get_profile()['measurement']['weight_kg'], 70)
        self.send(self.sample())
        self.assertEqual(len(self.rows()), 3)

    def test_unusable_source_update_does_not_keep_obsolete_weight_in_new_calculations(self):
        self.send(self.sample())
        before = self.rows()[0]
        history_version = service.list_measurements()['history_version']
        self.send(self.sample(2, 0))
        self.assertEqual(self.rows(), [before])
        self.assertIsNone(service.get_profile()['measurement'])
        self.assertEqual(service.list_measurements()['items'][0]['revision_status'], 'source_changed')
        self.assertNotEqual(service.list_measurements()['history_version'], history_version)
        with self.assertRaises(ApiError):
            fitness.estimate_workout({'workout_type': 'walking', 'minutes': 30})
        self.send(self.sample(3, 71))
        rows = self.rows()
        self.assertEqual((len(rows), rows[1]['source_revision'], rows[1]['replaces_measurement_id']), (2, 1, before['id']))
        self.assertEqual(service.get_profile()['measurement']['weight_kg'], 71)

    def test_live_sql_guards_prevent_overwrite_stale_branch_and_skipped_revision(self):
        self.send(self.sample())
        before = self.rows()[0]
        for fields in ("weight_kg=71", "measured_at='2020-01-11T00:00:00Z'", "source_revision=5"):
            with self.subTest(fields=fields), self.assertRaises(sqlite3.IntegrityError):
                with connect() as db:
                    db.execute(f"UPDATE body_measurements SET {fields} WHERE id=?", (before['id'],))
        for parent, revision in ((None, 0), (before['id'], 2)):
            with self.subTest(parent=parent), self.assertRaises(sqlite3.IntegrityError):
                with connect() as db:
                    db.execute('''INSERT INTO body_measurements(id,user_id,measured_at,weight_kg,source_type,
                        device_sample_id,replaces_measurement_id,source_revision) VALUES (?,'local-user',?,70,'health_connect',?,?,?)''',
                        (new_id(), before['measured_at'], before['device_sample_id'], parent, revision))
        self.assertEqual(self.rows(), [before])

    def test_failure_after_append_rolls_back_raw_versions_projection_and_history_cursor(self):
        self.send(self.sample())
        before = export_data('profile')['tables']
        history = service.list_measurements()
        with patch('app.application.profile.provenance.record_measurement', side_effect=RuntimeError('synthetic disk failure')):
            with self.assertRaises(RuntimeError):
                self.send(self.sample(2, 72))
        self.assertEqual(export_data('profile')['tables'], before)
        self.assertEqual(service.list_measurements(), history)

    def test_two_simultaneous_retries_append_only_one_revision(self):
        self.send(self.sample())
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.send(self.sample(2, 72)), range(2)))
        self.assertEqual(len(self.rows()), 2)
        self.assertEqual(sum(row['updated'] for row in results), 1)
        self.assertEqual(sum(row['duplicates'] for row in results), 1)
        with connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM current_body_measurements').fetchone()[0], 1)

    def test_device_erasure_removes_all_revisions_and_source_pointers(self):
        self.send(self.sample())
        self.send(self.sample(2, 72))
        result = device.disconnect(self.connection, delete_history=True)
        self.assertEqual(result['removed_measurements'], 2)
        self.assertEqual(self.rows(), [])
        self.assertIsNone(service.get_profile()['measurement'])
        with connect() as db:
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_saved_workout_weight_and_target_inputs_do_not_rewrite_after_source_revision(self):
        state = confirm_nutrition_scope('1998-01-01')
        service.update_profile({'version': state['profile']['version'], 'height_cm': 175, 'formula_sex': 'male', 'activity_level': 'light'})
        self.send(self.sample())
        preview = service.preview_goal({'goal_type': 'maintenance'})
        service.set_goal({'goal_type': 'maintenance', 'preview_fingerprint': preview['input_fingerprint']})
        target = service.get_profile()['target']
        with connect() as db:
            frozen_target = dict(db.execute('SELECT input_snapshot_json,measurement_id,bmr_kcal,tdee_kcal,kcal,algorithm_version FROM nutrition_targets WHERE id=?', (target['id'],)).fetchone())
        workout = fitness.create_workout(prepare_workout({'workout_type': 'walking', 'minutes': 30}), new_id())
        frozen = workout['calculation_inputs']
        self.send(self.sample(2, 72))
        self.assertEqual(fitness.get_workout(workout['id'])['calculation_inputs'], frozen)
        with connect() as db:
            old = dict(db.execute('SELECT * FROM nutrition_targets WHERE id=?', (target['id'],)).fetchone())
        self.assertEqual({key: old[key] for key in frozen_target}, frozen_target)
        inputs = json.loads(old['input_snapshot_json'])
        self.assertEqual({key: value for key, value in inputs.items() if key != 'field_provenance'}, target['inputs'])
        self.assertEqual(inputs['weight_kg'], 70)
        self.assertEqual(service.get_profile()['measurement']['weight_kg'], 72)

    def test_upgrade_links_only_matching_baseline_without_inventing_a_revision_chain(self):
        migrations = Path(self.temp.name) / 'old-migrations'
        migrations.mkdir()
        for migration in database.MIGRATIONS.glob('*.sql'):
            if migration.name < '041':
                shutil.copyfile(migration, migrations / migration.name)
        with patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'old.sqlite3')}):
            with patch.object(database, 'MIGRATIONS', migrations):
                migrate()
                with connect() as db:
                    db.execute("INSERT INTO device_connections(id,user_id,provider) VALUES ('old','local-user','health_connect')")
                    db.execute("""INSERT INTO device_samples(id,connection_id,external_id,sample_type,start_at,local_date,value,unit)
                        VALUES ('sample','old','raw-old','body_weight','2020-01-01T00:00:00Z','2020-01-01',70,'kg')""")
                    snapshot = {'sample_type': 'body_weight', 'value': 70, 'start_at': '2020-01-01T00:00:00Z'}
                    db.execute("""INSERT INTO device_body_sample_versions(id,connection_id,sample_id,revision,snapshot_json,capture_kind)
                        VALUES ('version','old','sample',0,?,'migration_baseline')""", (json.dumps(snapshot),))
                    for ident, value, moment in [('matching',70,'2020-01-01T00:00:00Z'), ('unknown',71,'unknown')]:
                        db.execute("""INSERT INTO body_measurements(id,user_id,measured_at,weight_kg,source_type,device_sample_id)
                            VALUES (?,'local-user',?,?,'health_connect','sample')""", (ident,moment,value))
                    before = [dict(row) for row in db.execute('SELECT * FROM body_measurements ORDER BY rowid')]
            migrate()
            with connect() as db:
                after = [dict(row) for row in db.execute('SELECT * FROM body_measurements ORDER BY rowid')]
                self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])
            self.assertTrue(all(all(row[key] == value for key, value in prior.items()) for row, prior in zip(after,before)))
            self.assertEqual([row['weight_source_version_id'] for row in after], ['version',None])
            self.assertTrue(all(row['source_revision'] == 0 and row['replaces_measurement_id'] is None for row in after))
