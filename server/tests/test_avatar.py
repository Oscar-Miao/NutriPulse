import base64
import io
import json
import os
import tempfile
import shutil
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from app.application.profile import avatar, provenance, service
from app.application.profile.privacy import delete_data, export_data
from app.infrastructure.db.database import connect, migrate
from app.infrastructure.db import database
from app.infrastructure.db.seed import seed
from app.shared.errors import ApiError
from tests.image_fixture import encoded_jpeg, image_bytes
from tests.profile_fixture import confirm_nutrition_scope, save_measurement


class AvatarTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'avatar.sqlite3')})
        self.environment.start()
        migrate()
        seed()

    def tearDown(self):
        self.environment.stop()
        self.temp.cleanup()

    def body(self, label='avatar'):
        return {'version': avatar.get()['version'], 'image_base64': encoded_jpeg(label), 'mime_type': 'image/jpeg'}

    def test_default_and_profile_metadata_contain_no_image_payload(self):
        current = avatar.get()
        self.assertFalse(current['has_image'])
        self.assertIsNone(current['image_base64'])
        avatar.update(self.body(), 'first')
        self.assertNotIn('image_base64', service.get_profile()['avatar'])
        field = next(item for item in provenance.current()['items'] if item['field'] == 'avatar.image_sha256')
        self.assertEqual(field['metadata']['source'], 'manual')
        self.assertFalse(field['can_review'])

    def test_save_is_normalized_and_metadata_is_removed(self):
        with Image.new('RGB', (1200, 600), 'red') as picture:
            exif = Image.Exif()
            exif[0x010e] = 'synthetic-private-metadata'
            raw = io.BytesIO()
            picture.save(raw, format='JPEG', exif=exif)
        body = self.body() | {'image_base64': base64.b64encode(raw.getvalue()).decode()}
        current = avatar.update(body, 'resized')['current']
        self.assertEqual((current['width'], current['height'], current['mime_type']), (512, 256, 'image/jpeg'))
        with Image.open(io.BytesIO(base64.b64decode(current['image_base64']))) as image:
            self.assertFalse(image.getexif())
        self.assertNotIn('synthetic-private', json.dumps(export_data('profile')))

    def test_boundary_rejects_unknown_fields_types_invalid_content_and_missing_key(self):
        body = self.body()
        for change in ({'image_base64': True}, {'image_base64': 'bad!'}, {'image_base64': ''},
                       {'image_base64': 'A' * 4_700_001}, {'mime_type': []}, {'mime_type': 'text/plain'},
                       {'image_base64': encoded_jpeg('x'), 'mime_type': 'image/png'}, {'extra': 1},
                       {'image_base64': None, 'mime_type': 'image/jpeg'}):
            with self.subTest(change=list(change)), self.assertRaises(ApiError):
                avatar.update(body | change, 'invalid')
        with self.assertRaises(ApiError):
            avatar.update(body, None)
        self.assertFalse(avatar.get()['has_image'])

    def test_parallel_retries_commit_one_avatar_and_one_request(self):
        body = self.body()
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: avatar.update(body, 'same-request'), range(4)))
        self.assertEqual({result['current']['version'] for result in results}, {results[0]['current']['version']})
        with connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM avatar_update_requests').fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM profile_field_events WHERE field_key='avatar.image_sha256'").fetchone()[0], 1)

    def test_stale_version_and_changed_key_content_never_overwrite_current_avatar(self):
        first = self.body('first')
        saved = avatar.update(first, 'first')['current']
        with self.assertRaises(ApiError):
            avatar.update(first | {'image_base64': encoded_jpeg('other')}, 'first')
        with self.assertRaises(ApiError):
            avatar.update(first | {'image_base64': encoded_jpeg('other')}, 'new')
        self.assertEqual(avatar.get(), saved)

    def test_original_request_retry_reports_later_replacement_without_reverting_it(self):
        first = self.body('first')
        applied = avatar.update(first, 'first')
        latest = avatar.update(self.body('second'), 'second')['current']
        retry = avatar.update(first, 'first')
        self.assertTrue(retry['superseded'])
        self.assertEqual(retry['applied_revision'], applied['applied_revision'])
        self.assertEqual(retry['current'], latest)

    def test_removal_keeps_a_new_version_and_no_image_copy_in_history(self):
        original = avatar.update(self.body(), 'first')['current']
        removed = avatar.update({'version': original['version'], 'image_base64': None}, 'remove')['current']
        self.assertFalse(removed['has_image'])
        self.assertIsNone(removed['image_base64'])
        self.assertNotEqual(removed['version'], original['version'])
        exported = export_data('profile')['tables']
        self.assertIsNone(exported['profile_avatars'][0]['image_base64'])
        self.assertNotIn(original['image_base64'], json.dumps(exported['profile_field_events']))

    def test_profile_erasure_removes_avatar_and_requests_and_fences_old_retry(self):
        body = self.body()
        avatar.update(body, 'first')
        delete_data('profile', 'DELETE_PROFILE')
        self.assertFalse(avatar.get()['has_image'])
        self.assertEqual(export_data('profile')['tables']['avatar_update_requests'], [])
        with self.assertRaises(ApiError):
            avatar.update(body, 'first')
        delete_data('all', 'DELETE_ALL')
        self.assertFalse(avatar.get()['has_image'])

    def test_avatar_never_recalculates_nutrition_or_changes_its_confirmation(self):
        confirm_nutrition_scope('1998-01-01')
        service.update_profile({'version': service.get_profile()['profile']['version'], 'height_cm': 175, 'formula_sex': 'male'})
        save_measurement({'version': service.get_profile()['measurements_version'], 'weight_kg': 70})
        preview = service.preview_goal({'goal_type': 'maintenance'})
        state = service.get_profile()
        avatar.update(self.body(), 'first')
        self.assertEqual(service.get_profile()['profile']['version'], state['profile']['version'])
        self.assertEqual(service.preview_goal({'goal_type': 'maintenance'})['input_fingerprint'], preview['input_fingerprint'])
        state = service.set_goal({'goal_type': 'maintenance', 'preview_fingerprint': preview['input_fingerprint']})
        avatar.update(self.body('second'), 'second')
        self.assertEqual(service.get_profile()['target']['id'], state['target']['id'])

    def test_source_event_failure_rolls_back_image_and_request_together(self):
        body = self.body()
        with patch('app.application.profile.provenance.record_changes', side_effect=RuntimeError('synthetic failure')):
            with self.assertRaisesRegex(RuntimeError, 'synthetic failure'):
                avatar.update(body, 'first')
        self.assertFalse(avatar.get()['has_image'])
        self.assertEqual(export_data('profile')['tables']['avatar_update_requests'], [])

    def test_upgrade_preserves_profile_and_starts_without_a_fabricated_avatar(self):
        old = Path(self.temp.name) / 'old-migrations'
        old.mkdir()
        for migration in database.MIGRATIONS.glob('*.sql'):
            if migration.name < '035':
                shutil.copyfile(migration, old / migration.name)
        with patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'old.sqlite3')}):
            with patch.object(database, 'MIGRATIONS', old):
                migrate()
                with connect() as db:
                    db.execute("UPDATE users SET display_name='合成旧昵称'")
                    db.execute('UPDATE profiles SET height_cm=175')
            migrate()
            self.assertFalse(avatar.get()['has_image'])
            self.assertEqual(service.get_profile()['profile']['display_name'], '合成旧昵称')
            self.assertEqual(service.get_profile()['profile']['height_cm'], 175)
