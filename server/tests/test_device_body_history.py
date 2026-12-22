import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.application.fitness import body_history, device
from app.application.profile import service, provenance
from app.application.profile.privacy import delete_data, deletion_preview, export_data
from app.infrastructure.db import database
from app.infrastructure.db.database import connect, migrate
from app.infrastructure.db.seed import seed
from app.shared.errors import ApiError
from tests.device_fixture import source_origin as origin


class DeviceBodyHistoryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'sources.sqlite3')})
        self.environment.start()
        migrate(); seed()
        self.connection = device.connect_device({'provider': 'health_connect'})['id']

    def tearDown(self):
        self.environment.stop(); self.temp.cleanup()

    def sample(self, **changes):
        return {'external_id': 'weight', 'sample_type': 'body_weight', 'local_date': '2020-01-01',
                'start_at': '2020-01-01T00:00:00.000000001Z', 'value': 70, 'source_metadata': origin()} | changes

    def send(self, sample):
        return device.import_samples(self.connection, {'samples': [sample]})

    def test_same_external_record_retries_do_not_add_another_received_version(self):
        first = self.send(self.sample())
        history = body_history.history(self.connection)
        retry = self.send(self.sample())
        self.assertEqual((first['imported'], retry['duplicates']), (1, 1))
        self.assertEqual(body_history.history(self.connection), history)
        self.assertEqual(history['items'][0]['snapshot']['source_metadata'], origin())
        with self.assertRaises(sqlite3.IntegrityError):
            with connect() as db:
                db.execute("UPDATE device_body_sample_versions SET snapshot_json='{}'")

    def test_source_revision_preserves_prior_value_and_source_without_rewriting_history(self):
        self.send(self.sample())
        self.send(self.sample(value=72, source_metadata=origin(2)))
        rows = body_history.history(self.connection)['items']
        self.assertEqual([row['snapshot']['value'] for row in rows], [72, 70])
        self.assertEqual([row['revision'] for row in rows], [1, 0])
        self.assertTrue(all(row['capture_kind'] == 'received' and row['received_at'] for row in rows))
        self.assertEqual(service.get_profile()['measurement']['weight_kg'], 72)
        field = next(row for row in provenance.current()['items'] if row['field'] == 'measurement.weight_kg')
        self.assertEqual(field['metadata']['source_ref'], 'health_connect:qa.synthetic.scale')

    def test_old_revision_changed_content_and_source_identity_are_rejected_atomically(self):
        self.send(self.sample(value=72, source_metadata=origin(2)))
        before = export_data('profile')['tables']
        for sample in (self.sample(), self.sample(value=71, source_metadata=origin(2)),
                       self.sample(value=72, source_metadata=origin(3, app='qa.other')),
                       self.sample(value=72, source_metadata=origin(3, record='other-record')),
                       self.sample(value=72, source_metadata=None)):
            with self.subTest(sample=sample), self.assertRaises(ApiError) as caught:
                self.send(sample)
            self.assertEqual((caught.exception.code, caught.exception.status), ('VERSION_CONFLICT', 409))
            self.assertEqual(export_data('profile')['tables'], before)

    def test_known_client_version_without_modified_time_cannot_be_reused_or_dropped(self):
        declared = origin() | {'last_modified_at': None}
        self.send(self.sample(source_metadata=declared))
        for metadata in (declared, declared | {'client_record_version': None},
                         declared | {'client_record_id': None}):
            with self.subTest(metadata=metadata), self.assertRaises(ApiError) as caught:
                self.send(self.sample(value=71, source_metadata=metadata))
            self.assertEqual(caught.exception.status, 409)
        self.assertEqual(body_history.history(self.connection)['total'], 1)
        self.send(self.sample(value=71, source_metadata=declared | {'client_record_version': 2}))
        self.assertEqual(body_history.history(self.connection)['total'], 2)

    def test_missing_metadata_cannot_revise_a_known_source_but_exact_retry_can_repeat(self):
        self.send(self.sample())
        sample = self.sample(); sample.pop('source_metadata')
        self.assertEqual(self.send(sample)['duplicates'], 1)
        before = body_history.history(self.connection)
        with self.assertRaises(ApiError):
            self.send(sample | {'value': 71})
        self.assertEqual(body_history.history(self.connection), before)

    def test_failed_later_item_rolls_back_samples_versions_and_connection_progress(self):
        self.send(self.sample(value=72, source_metadata=origin(2)))
        before = export_data('profile')['tables']
        with self.assertRaises(ApiError):
            device.import_samples(self.connection, {'samples': [
                self.sample(external_id='new', source_metadata=origin(record='new-source')),
                self.sample()]})
        self.assertEqual(export_data('profile')['tables'], before)

    def test_same_platform_record_cannot_be_duplicated_under_another_sync_identifier(self):
        self.send(self.sample())
        with self.assertRaises(ApiError) as caught:
            self.send(self.sample(external_id='another-alias'))
        self.assertEqual(caught.exception.code, 'VERSION_CONFLICT')
        self.assertEqual(body_history.history(self.connection)['total'], 1)

    def test_different_origin_fat_is_not_attached_to_a_known_weight_origin(self):
        self.send(self.sample())
        self.send(self.sample(external_id='other-fat', sample_type='body_fat', value=21,
                              source_metadata=origin(app='qa.other', record='fat-other')))
        self.assertIsNone(service.get_profile()['measurement']['body_fat_pct'])
        self.send(self.sample(external_id='matching-fat', sample_type='body_fat', value=20,
                              source_metadata=origin(record='fat-matching')))
        self.assertEqual(service.get_profile()['measurement']['body_fat_pct'], 20)
        self.assertEqual(body_history.history(self.connection)['total'], 3)

    def test_source_schema_sample_date_and_numeric_types_are_boundary_errors(self):
        for sample in (self.sample(value=True), self.sample(local_date='2019-12-31'),
                       self.sample(sample_type='body_fat', value=101),
                       self.sample(source_metadata={'app_id': 'incomplete'}),
                       self.sample(source_metadata=origin() | {'client_record_version': True}),
                       self.sample(source_metadata=origin() | {'last_modified_at': 'unknown'})):
            with self.subTest(sample=sample), self.assertRaises(ApiError) as caught:
                self.send(sample)
            self.assertEqual(caught.exception.code, 'VALIDATION_ERROR')
        self.assertEqual(body_history.history(self.connection)['total'], 0)

    def test_cursor_is_fenced_by_source_changes_and_privacy_epoch(self):
        self.send(self.sample())
        self.send(self.sample(value=71, source_metadata=origin(2)))
        first = body_history.history(self.connection, 1)
        last = body_history.history(self.connection, 1, first['next_cursor'])
        self.assertNotEqual(first['items'][0]['id'], last['items'][0]['id'])
        self.assertIsNone(last['next_cursor'])
        self.send(self.sample(value=72, source_metadata=origin(3)))
        with self.assertRaises(ApiError) as caught:
            body_history.history(self.connection, 1, first['next_cursor'])
        self.assertEqual(caught.exception.status, 409)
        current = body_history.history(self.connection, 1)
        delete_data('agent', 'DELETE_AGENT')
        with self.assertRaises(ApiError):
            body_history.history(self.connection, 1, current['next_cursor'])
        self.assertEqual(body_history.history(self.connection)['total'], 3)

    def test_retention_erasure_export_and_category_counts_cover_all_received_versions(self):
        self.send(self.sample())
        self.send(self.sample(value=71, source_metadata=origin(2)))
        self.assertEqual(len(export_data('profile')['tables']['device_body_sample_versions']), 2)
        self.assertEqual(deletion_preview('profile')['counts']['device_body_sample_versions'], 2)
        device.disconnect(self.connection, delete_history=False)
        self.assertEqual(body_history.history(self.connection)['total'], 2)
        device.disconnect(self.connection, delete_history=True)
        self.assertEqual(body_history.history(self.connection)['total'], 0)
        self.assertEqual(export_data('fitness')['tables']['device_body_sample_versions'], [])

    def test_upgrade_has_one_explicit_baseline_without_invented_prior_values_or_received_time(self):
        old = Path(self.temp.name) / 'old-migrations'; old.mkdir()
        for migration in database.MIGRATIONS.glob('*.sql'):
            if migration.name < '039': shutil.copyfile(migration, old / migration.name)
        with patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'old.sqlite3')}):
            with patch.object(database, 'MIGRATIONS', old):
                migrate()
                with connect() as db:
                    db.execute("INSERT INTO device_connections(id,user_id,provider) VALUES ('old','local-user','health_connect')")
                    db.execute("""INSERT INTO device_samples(id,connection_id,external_id,sample_type,start_at,local_date,value,unit)
                        VALUES ('sample','old','raw-old','body_weight','2020-01-01T00:00:00Z','2020-01-01',70,'kg')""")
            migrate()
            row = body_history.history('old')['items'][0]
            self.assertEqual(row['capture_kind'], 'migration_baseline')
            self.assertIsNone(row['received_at'])
            self.assertIsNone(row['snapshot']['source_metadata'])
            self.assertEqual(row['snapshot']['value'], 70)

    def test_history_boundary_and_owner_checks_reject_invalid_requests(self):
        for limit in (True, None, [], 0, 101, '', '1e2', 10 ** 5000):
            with self.subTest(limit=type(limit)), self.assertRaises(ApiError):
                body_history.history(self.connection, limit)
        for cursor in ('', 'x', 'bad.token', True):
            with self.subTest(cursor=cursor), self.assertRaises(ApiError):
                body_history.history(self.connection, cursor=cursor)
        with connect() as db:
            db.execute("INSERT INTO users(id,display_name) VALUES ('other','other')")
            db.execute("INSERT INTO device_connections(id,user_id,provider) VALUES ('foreign','other','health_connect')")
        with self.assertRaises(ApiError) as caught:
            body_history.history('foreign')
        self.assertEqual(caught.exception.status, 404)

    def test_fat_source_erasure_clears_all_its_received_versions_without_erasing_weight(self):
        self.send(self.sample())
        fat = self.sample(external_id='fat', sample_type='body_fat', value=20, source_metadata=origin(record='raw-fat'))
        self.send(fat)
        self.send(fat | {'value': 22, 'source_metadata': origin(2, record='raw-fat')})
        with connect() as db:
            db.execute("DELETE FROM device_samples WHERE external_id='fat'")
        history = body_history.history(self.connection)
        self.assertEqual(history['total'], 1)
        self.assertEqual(history['items'][0]['snapshot']['sample_type'], 'body_weight')
        self.assertIsNone(service.get_profile()['measurement']['body_fat_pct'])
        self.assertEqual(service.get_profile()['measurement']['weight_kg'], 70)
