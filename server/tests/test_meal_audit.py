import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.application.nutrition import service
from app.application.profile.privacy import delete_data, deletion_preview, export_data
from app.infrastructure.db.database import connect, migrate
from app.infrastructure.db.seed import seed
from app.shared.errors import ApiError
from app.shared.util import USER_ID


class MealAuditTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'audit.sqlite3')})
        self.environment.start()
        migrate()
        seed()
        self.meal = service.create_meal({'meal_type': 'lunch', 'items': [
            {'display_name': 'Synthetic meal', 'amount': 1, 'unit': '份', 'kcal': 100}]})

    def tearDown(self):
        self.environment.stop()
        self.temp.cleanup()

    def audits(self):
        with connect() as db:
            return [dict(row) for row in db.execute("SELECT * FROM audit_logs WHERE entity_type='meal' ORDER BY rowid")]

    def test_edit_records_operation_and_digests_without_copying_private_content(self):
        updated = service.update_meal(self.meal['id'], {'version': self.meal['version'], 'note': 'PRIVATE_MEAL_NOTE',
            'items': [{'display_name': 'PRIVATE_FOOD_NAME', 'amount': 2, 'unit': '个', 'kcal': 230}]}, request_id='qa-edit')
        rows = self.audits()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row['user_id'], row['action'], row['entity_id'], row['request_id']),
                         (USER_ID, 'meal.updated', self.meal['id'], 'qa-edit'))
        self.assertRegex(row['before_hash'], '^[0-9a-f]{64}$')
        self.assertRegex(row['after_hash'], '^[0-9a-f]{64}$')
        self.assertTrue(row['created_at'].endswith('+00:00'))
        self.assertNotEqual(row['before_hash'], row['after_hash'])
        self.assertNotIn('PRIVATE_', json.dumps(rows))
        self.assertEqual(updated['items'][0]['kcal'], 230)
        with self.assertRaises(ApiError):
            service.update_meal(self.meal['id'], {'version': self.meal['version'], 'note': 'stale'})
        self.assertEqual(self.audits(), rows)

    def test_delete_retry_and_restore_have_one_audit_each_and_link_matching_states(self):
        updated = service.update_meal(self.meal['id'], {'version': self.meal['version'], 'note': 'edited'})
        deleted = service.delete_meal(self.meal['id'], {'version': updated['version']}, request_id='qa-delete')
        service.delete_meal(self.meal['id'], {'version': updated['version']}, request_id='qa-retry')
        restored = service.restore_meal(self.meal['id'], {'version': deleted['version']}, request_id='qa-restore')
        rows = self.audits()
        self.assertEqual([row['action'] for row in rows], ['meal.updated', 'meal.deleted', 'meal.restored'])
        self.assertEqual(rows[0]['after_hash'], rows[1]['before_hash'])
        self.assertEqual(rows[1]['after_hash'], rows[2]['before_hash'])
        self.assertEqual([row['request_id'] for row in rows[1:]], ['qa-delete', 'qa-restore'])
        self.assertEqual((restored['status'], restored['note']), ('CONSUMED', 'edited'))
        with self.assertRaises(ApiError):
            service.restore_meal(self.meal['id'], {'version': deleted['version']})
        self.assertEqual(self.audits(), rows)

    def test_audit_failure_rolls_back_meal_items_outbox_and_revision(self):
        with connect() as db:
            before = db.execute('SELECT COUNT(*) FROM outbox_events').fetchone()[0]
            db.execute("""CREATE TRIGGER qa_reject_audit BEFORE INSERT ON audit_logs
                BEGIN SELECT RAISE(ABORT,'QA_AUDIT_FAILURE'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            service.update_meal(self.meal['id'], {'version': self.meal['version'], 'items': [
                {'display_name': 'must roll back', 'amount': 1, 'unit': '份', 'kcal': 500}]})
        self.assertEqual(service.get_meal(self.meal['id']), self.meal)
        self.assertEqual(self.audits(), [])
        with connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM outbox_events').fetchone()[0], before)

    def test_rejected_operations_do_not_generate_success_audits(self):
        for data in ({'version': self.meal['version'], 'status': 'DRAFT'},
                     {'version': self.meal['version'], 'items': []}):
            with self.assertRaises(ApiError):
                service.update_meal(self.meal['id'], data)
        with self.assertRaises(ApiError):
            service.delete_meal('0' * 32, {'version': self.meal['version']})
        deleted = service.delete_meal(self.meal['id'], {'version': self.meal['version']})
        with connect() as db:
            db.execute("UPDATE meals SET deleted_at='2000-01-01T00:00:00Z' WHERE id=?", (self.meal['id'],))
        with self.assertRaises(ApiError) as failure:
            service.restore_meal(self.meal['id'], {'version': deleted['version']})
        self.assertEqual(failure.exception.code, 'UNDO_EXPIRED')
        self.assertEqual([row['action'] for row in self.audits()], ['meal.deleted'])

    def test_category_export_and_erasure_include_only_owned_meal_audits(self):
        service.update_meal(self.meal['id'], {'version': self.meal['version'], 'note': 'edited'})
        with connect() as db:
            db.execute("INSERT INTO users(id,display_name) VALUES ('qa-other','Synthetic other')")
            for ident, owner, entity in [('other-meal', 'qa-other', 'meal'), ('own-profile', USER_ID, 'profile')]:
                db.execute("INSERT INTO audit_logs(id,user_id,action,entity_type,entity_id) VALUES (?,?,'qa',?,'qa')",
                           (ident, owner, entity))
        exported = export_data('diet')['tables']['audit_logs']
        self.assertEqual(len(exported), 1)
        self.assertEqual(exported[0]['entity_id'], self.meal['id'])
        self.assertEqual(deletion_preview('diet')['counts']['audit_logs'], 1)
        delete_data('agent', 'DELETE_AGENT')
        self.assertEqual(export_data('diet')['tables']['audit_logs'], exported)
        delete_data('diet', 'DELETE_DIET')
        self.assertEqual(export_data('diet')['tables']['audit_logs'], [])
        with connect() as db:
            self.assertEqual({row[0] for row in db.execute('SELECT id FROM audit_logs')}, {'other-meal', 'own-profile'})
