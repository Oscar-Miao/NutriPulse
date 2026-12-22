import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from app.application.profile.data_policy import get_settings, update_settings, cleanup_expired
from app.application.profile.privacy import delete_data, export_data
from app.application.recommendation.chat import new_chat, get_chat, send_message, close_chat, accept_proposal
from app.application.recommendation.service import recommend
from app.application.analytics.service import generate_diagnosis, rule_diagnosis
from app.infrastructure.agent import chat_memory
from app.infrastructure.agent.gateway import configured, invoke
from app.infrastructure.agent.sharing import POLICY_LOCK
from app.infrastructure.db.database import connect, migrate
from app.infrastructure.db.seed import seed
from app.shared.errors import ApiError
from app.shared.util import today
from app.workers.agent_tasks import get_task
from tests.profile_fixture import confirm_nutrition_scope


class DataPolicyTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'privacy.sqlite3')})
        self.environment.start()
        migrate()
        seed()
        confirm_nutrition_scope('1998-01-01')

    def tearDown(self):
        with POLICY_LOCK:
            chat_memory.clear_all()
        self.environment.stop()
        self.temp.cleanup()

    def settings(self, **changes):
        current = get_settings()
        body = {key: current[key] for key in ('agent_sharing_enabled', 'chat_retention_days', 'photo_retention_days', 'version')}
        return update_settings(body | changes)

    def test_defaults_minimize_sharing_and_block_outbound_before_connect(self):
        settings = get_settings()
        self.assertFalse(settings['agent_sharing_enabled'])
        self.assertEqual((settings['chat_retention_days'], settings['photo_retention_days']), (90, 7))
        with patch.dict(os.environ, {'NUTRIPULSE_AGENT_URL': 'http://127.0.0.1:9999'}), \
                patch('http.client.HTTPConnection') as connection:
            self.assertFalse(configured())
            with self.assertRaises(ApiError) as failure:
                invoke('food_chat', {'private': 'must stay local'})
            self.assertEqual(failure.exception.code, 'AGENT_SHARING_DISABLED')
            connection.return_value.connect.assert_not_called()

    def test_policy_boundary_types_and_concurrent_versions_are_strict(self):
        current = get_settings()
        body = {key: current[key] for key in ('agent_sharing_enabled', 'chat_retention_days', 'photo_retention_days', 'version')}
        for changes in ({'agent_sharing_enabled': 'true'}, {'chat_retention_days': True},
                        {'chat_retention_days': -1}, {'photo_retention_days': '7'}, {'version': True}):
            with self.assertRaises(ApiError):
                update_settings(body | changes)
        self.assertEqual(get_settings()['version'], current['version'])
        self.assertEqual(update_settings(body)['version'], current['version'])
        self.settings(agent_sharing_enabled=True)
        with self.assertRaises(ApiError) as stale:
            update_settings(body)
        self.assertEqual((stale.exception.code, stale.exception.status), ('VERSION_CONFLICT', 409))

    def test_unsaved_chat_supports_multiple_turns_and_explicit_meal_confirmation_without_text_rows(self):
        self.settings(agent_sharing_enabled=True, chat_retention_days=0)
        chat_id = new_chat()['id']
        replies = [{'reply': 'private-reply-1'}, {'reply': 'private-reply-2',
                    'proposal': {'meal_type': 'dinner', 'recipe_id': 'r1'}}]
        with patch('app.application.recommendation.chat.invoke', side_effect=replies) as agent:
            send_message(chat_id, 'private-prompt-1')
            send_message(chat_id, 'private-prompt-2')
        self.assertEqual(len(agent.call_args.args[1]['messages']), 3)
        current = get_chat(chat_id)
        self.assertFalse(current['history_retained'])
        self.assertEqual(len(current['messages']), 4)
        with connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM chat_messages').fetchone()[0], 0)
        meal = accept_proposal(chat_id)
        self.assertEqual(meal['status'], 'PLANNED')
        self.assertEqual(accept_proposal(chat_id)['meal_id'], meal['meal_id'])
        self.assertEqual(get_chat(chat_id)['messages'], [])

    def test_unsaved_context_closes_and_expires_without_recreating_history(self):
        self.settings(agent_sharing_enabled=True, chat_retention_days=0)
        chat_id = new_chat()['id']
        with patch('app.application.recommendation.chat.invoke', return_value={'reply': 'private'}):
            send_message(chat_id, 'private')
        now = time.monotonic()
        with patch('app.infrastructure.agent.chat_memory.time.monotonic', return_value=now + 1801):
            self.assertTrue(get_chat(chat_id)['context_expired'])
            with self.assertRaises(ApiError) as expired:
                send_message(chat_id, 'do not send')
            self.assertEqual(expired.exception.code, 'CHAT_CONTEXT_EXPIRED')
        another = new_chat()['id']
        close_chat(another)
        self.assertEqual(get_chat(another)['session']['status'], 'CLOSED')
        self.assertEqual(get_chat(another)['messages'], [])

    def test_disabling_history_clears_messages_and_secondary_text_copies_immediately(self):
        self.settings(agent_sharing_enabled=True)
        chat_id = new_chat()['id']
        with patch('app.application.recommendation.chat.invoke', return_value={'reply': 'sensitive-reply'}):
            send_message(chat_id, 'sensitive-prompt')
        ident = 'e' * 32
        with connect() as db:
            db.execute('''INSERT INTO agent_tasks(id,user_id,kind,scope_key,idempotency_key,input_hash,status,
                result_json,created_at) VALUES (?,'local-user','food_chat',?,'copy-key','hash','SUCCEEDED',?,?)''',
                       (ident, chat_id, json.dumps({'reply': 'sensitive-reply'}), datetime.now(timezone.utc).isoformat()))
            db.execute("""INSERT INTO agent_runs(id,user_id,agent_type,status,output_json,prompt_version)
                VALUES ('copy-run','local-user','food_chat','SUCCEEDED','sensitive-reply','test.v1')""")
        self.settings(chat_retention_days=0)
        with connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM chat_messages').fetchone()[0], 0)
            self.assertIsNone(db.execute('SELECT result_json FROM agent_tasks WHERE id=?', (ident,)).fetchone()[0])
            self.assertIsNone(db.execute("SELECT output_json FROM agent_runs WHERE id='copy-run'").fetchone()[0])
        self.assertEqual(get_task(ident)['error_code'], 'CONTENT_NOT_RETAINED')
        self.assertTrue(get_chat(chat_id)['context_expired'])

    def test_retention_cleans_old_text_and_audits_but_keeps_diagnostic_reports(self):
        self.settings(chat_retention_days=30)
        now = datetime.now(timezone.utc)
        old, recent, ancient = [(now - timedelta(days=days)).isoformat() for days in (31, 29, 181)]
        chat_id = new_chat()['id']
        report_id = generate_diagnosis(today(), today())['id']
        with connect() as db:
            for ident, created in [('old-msg', old), ('recent-msg', recent)]:
                db.execute("INSERT INTO chat_messages(id,session_id,role,content_redacted,created_at) VALUES (?,?,'user',?,?)",
                           (ident, chat_id, ident, created))
            db.execute("""INSERT INTO agent_runs(id,user_id,agent_type,status,created_at,output_json,prompt_version)
                VALUES ('old-chat-run','local-user','food_chat','SUCCEEDED',?,'old text','test.v1')""", (old,))
            db.execute("""INSERT INTO agent_runs(id,user_id,agent_type,status,created_at,prompt_version)
                VALUES ('ancient-run','local-user','nutrition_diagnosis','SUCCEEDED',?,'test.v1')""", (ancient,))
            db.execute('UPDATE diagnostic_reports SET agent_run_id=?,created_at=? WHERE id=?', ('ancient-run', ancient, report_id))
        self.assertEqual(len(get_chat(chat_id)['messages']), 1)
        counts = cleanup_expired(now)
        self.assertEqual(counts['chat_messages'], 1)
        with connect() as db:
            self.assertIsNone(db.execute("SELECT output_json FROM agent_runs WHERE id='old-chat-run'").fetchone()[0])
            self.assertIsNone(db.execute("SELECT 1 FROM agent_runs WHERE id='ancient-run'").fetchone())
            self.assertIsNone(db.execute('SELECT agent_run_id FROM diagnostic_reports WHERE id=?', (report_id,)).fetchone()[0])
            self.assertIsNotNone(db.execute('SELECT content_json FROM diagnostic_reports WHERE id=?', (report_id,)).fetchone())

    def test_erasure_rejects_late_chat_recommendation_and_diagnostic_writes(self):
        self.settings(agent_sharing_enabled=True)
        chat_id = new_chat()['id']
        def erase_chat(*args, **kwargs):
            delete_data('agent', 'DELETE_AGENT')
            return {'reply': 'late private reply'}
        with patch('app.application.recommendation.chat.invoke', side_effect=erase_chat):
            with self.assertRaises(ApiError) as late:
                send_message(chat_id, 'late private prompt')
        self.assertEqual(late.exception.code, 'VERSION_CONFLICT')
        def erase_recommendation(*args, **kwargs):
            delete_data('agent', 'DELETE_AGENT')
            return {'recipe_ids': ['r1']}
        with patch('app.application.recommendation.service.configured', return_value=True), \
                patch('app.application.recommendation.service.invoke', side_effect=erase_recommendation):
            with self.assertRaises(ApiError):
                recommend({'meal_type': 'dinner'})
        def erase_diagnosis(start, end):
            value = rule_diagnosis(start, end, allow_agent=False)
            delete_data('agent', 'DELETE_AGENT')
            return value
        with patch('app.application.analytics.service.rule_diagnosis', side_effect=erase_diagnosis):
            with self.assertRaises(ApiError):
                generate_diagnosis(today(), today())
        with connect() as db:
            for table in ('chat_messages', 'recommendation_sessions', 'diagnostic_reports'):
                self.assertEqual(db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0], 0)

    def test_full_erasure_resets_privacy_without_reusing_a_prior_policy_version(self):
        previous = self.settings(agent_sharing_enabled=True, chat_retention_days=0, photo_retention_days=-1)
        delete_data('all', 'DELETE_ALL')
        current = get_settings()
        self.assertFalse(current['agent_sharing_enabled'])
        self.assertEqual((current['chat_retention_days'], current['photo_retention_days']), (90, 7))
        self.assertGreater(current['version'], previous['version'])
        self.assertIn('privacy_settings', export_data('all')['tables'])
