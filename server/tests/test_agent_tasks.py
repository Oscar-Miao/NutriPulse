import base64
import http.client
import json
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from app.api.http import NutriPulseServer
from app.application.recommendation.chat import new_chat, get_chat
from app.application.nutrition.scan import confirm_scan
from app.application.profile.privacy import delete_data
from app.infrastructure.db.database import connect, migrate
from app.infrastructure.db.seed import seed
from app.shared.errors import ApiError
from app.workers.agent_tasks import get_task
from app.application.profile.data_policy import get_settings
from tests.image_fixture import encoded_jpeg
from tests.profile_fixture import confirm_nutrition_scope


class ControlledGateway(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.inputs.append(body)
        output = {'reply': '请先选择用餐场景'} if body['agent_type'] == 'food_chat' else {
            'items': [{'name': '米饭', 'estimated_grams': 100, 'kcal': 116,
                       'carb_g': 25.9, 'protein_g': 2.6, 'fat_g': 0.3, 'confidence': 0.8}]}
        raw = json.dumps(output).encode()
        self.send_response(200)
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        if self.server.hold:
            self.server.entered.set()
            self.connection.settimeout(5)
            # A real socket EOF proves cancellation disconnected the upstream.
            if self.connection.recv(1) == b'':
                self.server.disconnected.set()
            return
        self.wfile.write(raw)


class AgentTaskTest(unittest.TestCase):
    def change_privacy(self, **changes):
        policy = get_settings()
        fields = {key: policy[key] for key in ('agent_sharing_enabled', 'chat_retention_days', 'photo_retention_days', 'version')}
        return self.call('PUT', '/privacy/settings', fields | changes)

    def test_revoking_sharing_closes_inflight_upstream_and_blocks_new_tasks(self):
        self.gateway.hold = True
        request = self.chat_request()
        task = self.call('POST', '/agent/tasks', request, 'revoke-chat')[1]['data']
        self.assertTrue(self.gateway.entered.wait(3))
        self.assertEqual(self.change_privacy(agent_sharing_enabled=False)[0], 200)
        self.assertTrue(self.gateway.disconnected.wait(2))
        self.assertNotEqual(self.wait(task['id'])['status'], 'SUCCEEDED')
        self.assertEqual(get_chat(request['chat_id'])['messages'], [])
        self.assertEqual(self.call('POST', '/agent/tasks', self.chat_request(), 'no-sharing')[0], 403)
        self.assertEqual(len(self.gateway.inputs), 1)

    def test_unsaved_task_result_is_available_in_memory_and_removed_on_close(self):
        self.assertEqual(self.change_privacy(chat_retention_days=0)[0], 200)
        request = self.chat_request()
        task = self.call('POST', '/agent/tasks', request, 'ephemeral-chat')[1]['data']
        result = self.wait(task['id'])
        self.assertEqual(result['status'], 'SUCCEEDED')
        self.assertIsInstance(result['result']['reply'], str)
        with connect() as db:
            self.assertIsNone(db.execute('SELECT result_json FROM agent_tasks WHERE id=?', (task['id'],)).fetchone()[0])
            self.assertEqual(db.execute('SELECT COUNT(*) FROM chat_messages').fetchone()[0], 0)
        self.assertEqual(self.call('POST', f"/agent/chats/{request['chat_id']}/close", {})[0], 200)
        self.assertEqual(get_task(task['id'])['error_code'], 'CONTENT_NOT_RETAINED')
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.gateway = ThreadingHTTPServer(('127.0.0.1', 0), ControlledGateway)
        self.gateway.inputs = []
        self.gateway.hold = False
        self.gateway.entered = threading.Event()
        self.gateway.disconnected = threading.Event()
        self.gateway_thread = threading.Thread(target=self.gateway.serve_forever, daemon=True)
        self.gateway_thread.start()
        self.environment = patch.dict(os.environ, {
            'NUTRIPULSE_DB': str(Path(self.temp.name) / 'qa.sqlite3'),
            'NUTRIPULSE_API_TOKEN': 'test-token',
            'NUTRIPULSE_AGENT_URL': f'http://127.0.0.1:{self.gateway.server_port}',
        })
        self.environment.start()
        migrate()
        seed()
        # These existing gateway fixtures represent an explicitly opted-in user.
        confirm_nutrition_scope('1998-01-01')
        with connect() as db:
            db.execute('UPDATE privacy_settings SET agent_sharing_enabled=1')
        self.server = NutriPulseServer(('127.0.0.1', 0))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(3)
        self.gateway.shutdown()
        self.gateway.server_close()
        self.gateway_thread.join(3)
        self.environment.stop()
        self.temp.cleanup()

    def call(self, method, path, payload=None, key=None, *, authenticated=True):
        connection = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        try:
            headers = {'Authorization': 'Bearer test-token', 'Content-Type': 'application/json'}
            if not authenticated:
                del headers['Authorization']
            if key:
                headers['Idempotency-Key'] = key
            connection.request(method, '/api/v1' + path,
                               json.dumps(payload) if payload is not None else None, headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def chat_request(self, chat_id=None):
        return {'kind': 'food_chat', 'chat_id': chat_id or new_chat()['id'],
                'payload': {'content': '今晚吃什么'}}

    def scan_request(self):
        return {'kind': 'food_vision', 'scan_operation_key': 'same-photo',
                'payload': {'image_base64': encoded_jpeg('task-photo'), 'mime_type': 'image/jpeg'}}

    def wait(self, task_id):
        end = time.monotonic() + 4
        while time.monotonic() < end:
            with self.server.agent_tasks.changed:
                task = get_task(task_id)
                if task['status'] not in ('QUEUED', 'PROCESSING'):
                    return task
                self.server.agent_tasks.changed.wait(0.05)
        self.fail('Task did not finish')

    def test_success_is_idempotent_and_cannot_be_cancelled_after_commit(self):
        request = self.chat_request()
        status, response = self.call('POST', '/agent/tasks', request, 'chat-once')
        self.assertEqual(status, 202)
        task = self.wait(response['data']['id'])
        self.assertEqual(task['status'], 'SUCCEEDED')
        repeated = self.call('POST', '/agent/tasks', request, 'chat-once')[1]['data']
        self.assertEqual(repeated['id'], task['id'])
        self.assertEqual(len(self.gateway.inputs), 1)
        cancelled = self.call('POST', f"/agent/tasks/{task['id']}/cancel", {})[1]['data']
        self.assertEqual(cancelled['status'], 'SUCCEEDED')
        self.assertEqual(len(get_chat(request['chat_id'])['messages']), 2)
        with connect() as db:
            db.execute("UPDATE chat_sessions SET status='ACCEPTED' WHERE id=?", (request['chat_id'],))
        self.assertEqual(self.call('POST', '/agent/tasks', request, 'chat-once')[1]['data']['id'], task['id'])
        changed = {**request, 'payload': {'content': 'changed'}}
        self.assertEqual(self.call('POST', '/agent/tasks', changed, 'chat-once')[1]['code'], 'VERSION_CONFLICT')

    def test_sse_cancellation_closes_real_upstream_and_never_writes_messages(self):
        self.gateway.hold = True
        request = self.chat_request()
        task = self.call('POST', '/agent/tasks', request, 'cancel-chat')[1]['data']
        self.assertTrue(self.gateway.entered.wait(3))
        self.assertEqual(get_chat(request['chat_id'])['pending_task']['id'], task['id'])
        stream = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=4)
        try:
            stream.request('GET', f"/api/v1/agent/tasks/{task['id']}/events",
                           headers={'Authorization': 'Bearer test-token'})
            response = stream.getresponse()
            self.assertEqual(response.getheader('Content-Type'), 'text/event-stream; charset=utf-8')
            self.assertEqual(response.getheader('Cache-Control'), 'no-store')
            self.assertIn(b'event: state', response.readline())
            self.call('POST', f"/agent/tasks/{task['id']}/cancel", {})
            self.assertIn(b'CANCELLED', response.read())
        finally:
            stream.close()
        self.assertTrue(self.gateway.disconnected.wait(2))
        self.assertEqual(get_chat(request['chat_id'])['messages'], [])
        self.assertEqual(self.wait(task['id'])['status'], 'CANCELLED')

    def test_cancelled_scan_is_not_confirmable_and_can_explicitly_retry(self):
        self.gateway.hold = True
        request = self.scan_request()
        task = self.call('POST', '/agent/tasks', request, 'scan-first')[1]['data']
        self.assertTrue(self.gateway.entered.wait(3))
        self.call('POST', f"/agent/tasks/{task['id']}/cancel", {})
        self.assertTrue(self.gateway.disconnected.wait(2))
        with connect() as db:
            scan = dict(db.execute('SELECT * FROM food_scan_jobs').fetchone())
        self.assertEqual(scan['status'], 'CANCELLED')
        with self.assertRaises(ApiError):
            confirm_scan(scan['id'], {'meal_type': 'lunch'})
        self.gateway.hold = False
        retried = self.call('POST', '/agent/tasks', request, 'scan-retry')[1]['data']
        result = self.wait(retried['id'])
        self.assertEqual(result['status'], 'SUCCEEDED')
        self.assertEqual(result['result']['id'], scan['id'])
        self.assertEqual(result['result']['status'], 'REVIEW_REQUIRED')

    def test_timeout_cancels_transport_and_stays_terminal(self):
        self.gateway.hold = True
        request = self.chat_request()
        real_timer = threading.Timer
        def deadline(seconds, *args, **kwargs):
            self.assertEqual(seconds, 60)
            return real_timer(1, *args, **kwargs)
        with patch('app.workers.agent_tasks.Timer', side_effect=deadline):
            task = self.call('POST', '/agent/tasks', request, 'timeout-chat')[1]['data']
            self.assertTrue(self.gateway.entered.wait(3))
        self.assertTrue(self.gateway.disconnected.wait(2))
        self.assertEqual(self.wait(task['id'])['status'], 'TIMED_OUT')
        self.assertEqual(get_chat(request['chat_id'])['messages'], [])

    def test_tasks_queries_streams_and_cancellation_require_authentication(self):
        status, response = self.call('POST', '/agent/tasks', self.chat_request(), 'private-task')
        ident = response['data']['id']
        for method, path in [('GET', f'/agent/tasks/{ident}'),
                             ('GET', f'/agent/tasks/{ident}/events'),
                             ('POST', f'/agent/tasks/{ident}/cancel')]:
            self.assertEqual(self.call(method, path, authenticated=False)[0], 401)
        self.assertEqual(self.call('POST', '/agent/tasks', self.chat_request(), 'blocked', authenticated=False)[0], 401)

    def test_privacy_erasure_cancels_inflight_task_without_resurrecting_data(self):
        self.gateway.hold = True
        task = self.call('POST', '/agent/tasks', self.scan_request(), 'erase-scan')[1]['data']
        self.assertTrue(self.gateway.entered.wait(3))
        delete_data('agent', 'DELETE_AGENT', before_delete=self.server.agent_tasks.cancel_all)
        self.assertTrue(self.gateway.disconnected.wait(2))
        self.server.agent_tasks.pool.shutdown(wait=True)
        with connect() as db:
            for table in ('agent_tasks', 'agent_runs', 'food_scan_jobs'):
                self.assertEqual(db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0], 0)

    def test_restart_marks_unrecoverable_inmemory_request_failed(self):
        with connect() as db:
            db.execute("""INSERT INTO agent_tasks(id,user_id,kind,scope_key,idempotency_key,input_hash,status,created_at)
                VALUES ('restart-task','local-user','food_vision','photo','retry-key','hash','PROCESSING','2026-11-01')""")
        self.server.agent_tasks.recover()
        self.assertEqual(get_task('restart-task')['error_code'], 'SERVER_RESTARTED')

    def test_late_failed_scan_attempt_returns_authoritative_newer_result(self):
        entered, release = threading.Event(), threading.Event()
        def stale_gateway(*args, **kwargs):
            entered.set()
            self.assertTrue(release.wait(3))
            raise ApiError('AGENT_UNAVAILABLE', 'old attempt failed', 503)
        with patch('app.application.nutrition.scan.invoke', side_effect=stale_gateway):
            task = self.call('POST', '/agent/tasks', self.scan_request(), 'stale-scan')[1]['data']
            self.assertTrue(entered.wait(3))
            with connect() as db:
                db.execute("""UPDATE food_scan_jobs SET attempt_id='newer',status='REVIEW_REQUIRED',
                    result_json='{"items":[],"warnings":[]}' WHERE idempotency_key='same-photo'""")
            release.set()
            final = self.wait(task['id'])
        self.assertEqual(final['status'], 'SUCCEEDED')
        self.assertEqual(final['result']['status'], 'REVIEW_REQUIRED')

    def test_invalid_content_fails_before_external_request(self):
        request = self.chat_request()
        request['payload']['content'] = ['not a string']
        self.assertEqual(self.call('POST', '/agent/tasks', request, 'invalid')[0], 400)
        self.assertEqual(self.gateway.inputs, [])
