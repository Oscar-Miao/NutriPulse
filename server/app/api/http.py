from __future__ import annotations

import json
import ipaddress
import os
import re
import secrets
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from app.application.analytics import service as analytics
from app.application.analytics import report as analytics_report
from app.application.fitness import service as fitness
from app.application.fitness import recovery as fitness_recovery
from app.application.fitness import device as devices
from app.application.fitness import body_history as device_body_history
from app.application.fitness import body_sync as device_body_sync
from app.application.fitness import conflicts as fitness_conflicts
from app.application.nutrition import service as nutrition
from app.application.nutrition import scan as food_scan
from app.application.profile import service as profile
from app.application.profile import privacy
from app.application.profile import avatar as profile_avatar
from app.application.profile import data_policy
from app.application.profile import metabolism as metabolism_settings
from app.application.profile import calibration as metabolic_calibration
from app.infrastructure.agent import chat_memory
from app.infrastructure.agent.sharing import POLICY_LOCK
from app.application.recommendation import service as recommendation
from app.application.recommendation import chat as food_chat
from app.agent.memory import ALLOWED_CHECKIN_TAGS, MemoryManager
from app.agent.trace import TraceRepository
from app.api.admin_web import ADMIN_HTML
from app.application.agent.decision_card import DecisionCardService
from app.application.auth.service import AuthService
from app.infrastructure.llm.cache import CacheRepository
from app.infrastructure.db.database import connect, migrate, transaction
from app.infrastructure.db.seed import seed
from app.infrastructure.content.feed import refresh_feed, public_articles
from app.infrastructure.auth.pairing import PairingManager
from app.workers.scheduler import start_backup_worker, start_feed_worker, start_retention_worker
from app.workers.outbox import start_outbox_worker
from app.workers.agent_tasks import AgentTasks, get_task
from app.infrastructure.agent.operation import ACTIVE
from app.config import ServerConfig
from app.shared.errors import ApiError, require
from app.shared.observability import log_failure, record_request, recent_requests
from app.shared.util import DEFAULT_USER_ID, current_user_id, new_id, today, user_scope


MAX_BODY = 5 * 1024 * 1024
# 应用服务（构造注入仓储/规则/餐食门面），路由只调对象方法。
auth_service = AuthService()
memory_manager = MemoryManager()
trace_repository = TraceRepository()
cache_repository = CacheRepository()
decision_cards = DecisionCardService(memory_manager=memory_manager, trace_repository=trace_repository)


class Handler(BaseHTTPRequestHandler):
    server_version = "NutriPulse/2.0"

    def log_message(self, format, *args):
        # The default format includes URL query strings, which can contain
        # health data. Keep the transport log limited to method and status.
        pass

    def _config(self) -> ServerConfig:
        cfg = getattr(self.server, "config", None)
        return cfg if isinstance(cfg, ServerConfig) else ServerConfig.from_env()

    def _send_cors_headers(self):
        allow_origin = self._config().cors_allow_origin(self.headers.get("Origin"))
        if allow_origin:
            self.send_header("Access-Control-Allow-Origin", allow_origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, PATCH, DELETE, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type, Idempotency-Key")
            self.send_header("Access-Control-Expose-Headers", "X-Request-Id, Content-Disposition")

    def _send(self, status: int, data: dict | list, request_id: str):
        body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Request-Id", request_id)
        self.send_header("Cache-Control", "no-store")
        self._send_cors_headers()
        self.end_headers()
        self.wfile.write(body)

    def _send_pdf(self, body: bytes, request_id: str, period: str, end: str):
        self.send_response(200)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Disposition", f'attachment; filename="NutriPulse_{period}_{end}.pdf"')
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Request-Id", request_id)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self._send_cors_headers()
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html: str, request_id: str):
        body = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Request-Id", request_id)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length < 0 or length > MAX_BODY:
            raise ApiError("PAYLOAD_TOO_LARGE", "请求体过大", 413)
        if not length:
            return {}
        try:
            obj = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeError, ValueError):
            raise ApiError("VALIDATION_ERROR", "请求体必须是 UTF-8 JSON")
        if not isinstance(obj, dict):
            raise ApiError("VALIDATION_ERROR", "请求体必须是 JSON 对象")
        return obj

    def _authorized(self, admin_only: bool = False) -> str:
        # 1. Check multi-user session token first (supports multiple isolated users & admin role).
        token = os.environ.get("NUTRIPULSE_API_TOKEN", "")
        authorization = self.headers.get("Authorization", "")
        if authorization:
            session = auth_service.resolve_session(authorization)
            if session is not None:
                if admin_only and session["role"] != "admin":
                    raise ApiError("FORBIDDEN", "此操作仅限管理员执行", 403)
                return session["user_id"]
        # 2. Check server-side administrator token & device pairing token (bound to DEFAULT_USER_ID).
        if not token:
            if authorization:
                raise ApiError("UNAUTHORIZED", "登录状态已失效，请重新登录", 401)
            return DEFAULT_USER_ID
        if secrets.compare_digest(authorization, f"Bearer {token}"):
            return DEFAULT_USER_ID
        pairing = getattr(self.server, "pairing", None)
        if not admin_only and pairing is not None and pairing.authorizes(authorization):
            return DEFAULT_USER_ID
        raise ApiError("UNAUTHORIZED", "访问凭据无效或已过期，请重新登录或配对", 401)

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_PATCH(self):
        self._dispatch("PATCH")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def do_OPTIONS(self):
        request_id = new_id()
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_header("X-Request-Id", request_id)
        self.send_header("Access-Control-Max-Age", "600")
        self._send_cors_headers()
        self.end_headers()

    def _dispatch(self, method: str):
        request_id = new_id()
        started = time.perf_counter()
        path = ""
        status = 500
        error_code = None
        exception_type = None
        try:
            parsed = urlparse(self.path)
            path = parsed.path
            query = {k: v[-1] for k, v in parse_qs(parsed.query, keep_blank_values=True).items()}
            if method == "GET" and path in ("/admin", "/admin/"):
                self._send_html(ADMIN_HTML, request_id)
                status = 200
                return
            public_post = method == "POST" and path in (
                "/api/v1/auth/pair",
                "/api/v1/auth/register",
                "/api/v1/auth/login",
            )
            active_user_id = DEFAULT_USER_ID
            if path not in ("/health", "/api/v1/health") and not public_post:
                active_user_id = self._authorized(
                    admin_only=path == "/api/v1/auth/pair-code" or path.startswith("/api/v1/admin/")
                )
            body = self._body() if method in ("POST", "PUT", "PATCH", "DELETE") else {}
            with user_scope(active_user_id):
                stream = re.fullmatch(r'/api/v1/agent/tasks/([0-9a-f]{32})/events', path)
                if method == 'GET' and stream:
                    get_task(stream[1])
                    status = 200
                    self._stream_agent(stream[1], request_id)
                    return
                if method == "POST" and path == "/api/v1/reports":
                    pdf = analytics_report.build_report(body)
                    self._send_pdf(pdf, request_id, body.get("period", "week"), body.get("end") or today())
                    status = 200
                    return
                data, status = self._route(method, path, query, body, request_id)
            self._send(status, {"data": data, "request_id": request_id}, request_id)
        except ApiError as exc:
            status = exc.status
            error_code = exc.code
            if exc.status >= 500:
                log_failure("HTTP service failure", exc, request_id=request_id)
            self._send(exc.status, {"code": exc.code, "message": exc.message,
                                    "request_id": request_id, "retryable": exc.status >= 500}, request_id)
        except Exception as exc:
            status = 500
            error_code = "INTERNAL_ERROR"
            exception_type = type(exc).__name__
            log_failure("HTTP internal failure", exc, request_id=request_id)
            self._send(500, {"code": "INTERNAL_ERROR", "message": "服务暂不可用",
                             "request_id": request_id, "retryable": True}, request_id)
        finally:
            record_request(request_id, method, path, status,
                           (time.perf_counter() - started) * 1000,
                           error_code, exception_type)

    def _stream_agent(self, task_id: str, request_id: str) -> None:
        manager = self.server.agent_tasks
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Request-Id', request_id)
        self.send_header('X-Accel-Buffering', 'no')
        self.send_header('Connection', 'close')
        self._send_cors_headers()
        self.end_headers()
        self.close_connection = True
        self.connection.settimeout(10)
        previous = None
        try:
            while True:
                with manager.changed:
                    revision = manager.revision
                try:
                    snapshot = get_task(task_id)
                except ApiError as error:
                    # Erasure may remove a task while the stream is open.
                    snapshot = {'id': task_id, 'status': 'FAILED',
                                'error_code': error.code, 'error_message': error.message}
                if snapshot['status'] != previous:
                    event = 'state' if snapshot['status'] in ACTIVE else (
                        'result' if snapshot['status'] == 'SUCCEEDED' else 'error')
                    frame = f'event: {event}\ndata: {json.dumps(snapshot, ensure_ascii=False)}\n\n'
                    previous = snapshot['status']
                else:
                    frame = ': keep-alive\n\n'
                self.wfile.write(frame.encode('utf-8'))
                self.wfile.flush()
                if snapshot['status'] not in ACTIVE:
                    return
                with manager.changed:
                    if manager.revision == revision:
                        manager.changed.wait(timeout=5)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
            # A disconnected observer must not leave a chargeable model call running.
            manager.stop(task_id)

    def _route(self, method: str, path: str, query: dict, body: dict, request_id: str):
        if method == "GET" and path in ("/health", "/api/v1/health"):
            with connect() as db:
                db.execute("SELECT 1").fetchone()
            cfg = self._config()
            return {"status": "ok", "database": "ok", "mode": cfg.mode, "version": "2.0.0"}, 200
        if not path.startswith("/api/v1/"):
            raise ApiError("NOT_FOUND", "接口不存在", 404)
        path = path[len("/api/v1"):]
        if method == "POST" and path == "/auth/pair":
            cfg = self._config()
            if not cfg.is_cloud and not ipaddress.ip_address(self.client_address[0]).is_private:
                raise ApiError("PAIRING_FORBIDDEN", "仅允许私有网络设备配对", 403)
            pairing = getattr(self.server, "pairing", None)
            if pairing is None:
                raise ApiError("PAIRING_UNAVAILABLE", "此服务未启用配对", 503)
            return pairing.redeem(body.get("code")), 201
        if method == "POST" and path == "/auth/pair-code":
            pairing = getattr(self.server, "pairing", None)
            if pairing is None:
                raise ApiError("PAIRING_UNAVAILABLE", "此服务未启用配对", 503)
            return pairing.issue_code(), 201
        if method == "POST" and path == "/auth/register":
            return auth_service.register(body), 201
        if method == "POST" and path == "/auth/login":
            return auth_service.login(body), 200
        if method == "POST" and path == "/auth/logout":
            return auth_service.logout(self.headers.get("Authorization", "")), 200
        if method == "GET" and path == "/auth/me":
            return auth_service.me(), 200
        if method == "GET" and path == "/admin/overview":
            return auth_service.admin_overview(), 200
        if method == "GET" and path == "/admin/users":
            return auth_service.admin_list_users(query.get("status")), 200
        match = re.fullmatch(r"/admin/users/([A-Za-z0-9_-]{1,64})/approve", path)
        if match and method == "POST":
            return auth_service.admin_approve(match[1], body), 200
        match = re.fullmatch(r"/admin/users/([A-Za-z0-9_-]{1,64})/reject", path)
        if match and method == "POST":
            return auth_service.admin_reject(match[1]), 200
        match = re.fullmatch(r"/admin/users/([A-Za-z0-9_-]{1,64})", path)
        if match and method == "PATCH":
            return auth_service.admin_update_user(match[1], body), 200
        if method == "GET" and path == "/diagnostics/logs":
            try:
                limit = int(query.get("limit", "100"))
            except ValueError:
                raise ApiError("VALIDATION_ERROR", "limit 必须是 1-500 的整数")
            try:
                return recent_requests(limit), 200
            except ValueError:
                raise ApiError("VALIDATION_ERROR", "limit 必须是 1-500 的整数")
        if method == "GET" and path == "/profile":
            include_avatar = query.get('include_avatar', 'false')
            require(include_avatar in ('true', 'false'), '头像读取参数须为 true 或 false')
            return profile.get_profile(include_avatar_image=include_avatar == 'true'), 200
        if method == 'GET' and path == '/profile/avatar':
            return profile_avatar.get(), 200
        if method == 'POST' and path == '/profile/avatar':
            return profile_avatar.update(body, self.headers.get('Idempotency-Key')), 200
        if method == 'GET' and path == '/profile/fields':
            from app.application.profile import provenance
            return provenance.current(), 200
        if method == 'POST' and path == '/profile/fields/review':
            from app.application.profile import provenance
            return provenance.review(body), 200
        if method == 'GET' and path == '/profile/fields/history':
            from app.application.profile import provenance
            return provenance.history(query.get('field'), query.get('limit', '20'), query.get('offset', '0')), 200
        if method == "PUT" and path == "/profile":
            return profile.update_profile(body), 200
        if method == 'POST' and path == '/metabolism/preview':
            return metabolism_settings.preview(body), 200
        if method == 'PUT' and path == '/metabolism':
            return metabolism_settings.update(body), 200
        if method == 'GET' and path == '/metabolism/calibrations':
            return metabolic_calibration.history(), 200
        if method == 'POST' and path == '/metabolism/calibrations/preview':
            return metabolic_calibration.preview(body), 200
        if method == 'POST' and path == '/metabolism/calibrations':
            return metabolic_calibration.apply(body), 200
        calibration_match = re.fullmatch(r'/metabolism/calibrations/([0-9a-f]{32})', path)
        if method == 'GET' and calibration_match:
            return metabolic_calibration.detail(calibration_match[1]), 200
        if method == "PUT" and path == "/training-profile":
            return profile.set_training_profile(body), 200
        if method == 'POST' and path == '/measurements/preview':
            return profile.preview_measurement(body), 200
        if method == "POST" and path == "/measurements":
            return profile.add_measurement(body, self.headers.get('Idempotency-Key')), 201
        if method == 'GET' and path == '/measurements':
            require('offset' not in query, '测量历史已改用 cursor，请重新读取第一页')
            return profile.list_measurements(query.get('limit', '50'), query.get('cursor')), 200
        if method == "POST" and path == "/goals":
            return profile.set_goal(body), 201
        if method == "POST" and path == "/goals/preview":
            return profile.preview_goal(body), 200
        if method == "PUT" and path == "/preferences":
            return profile.set_preferences(body), 200
        if method == 'GET' and path == '/preferences/catalog':
            return profile.preferences_catalog(), 200
        if method == 'POST' and path == '/preferences/preview':
            return profile.preview_preferences(body), 200
        if method == "GET" and path == "/privacy/export":
            return privacy.export_data(query.get("category", "all")), 200
        if method == 'GET' and path == '/privacy/settings':
            return data_policy.get_settings(), 200
        if method == 'PUT' and path == '/privacy/settings':
            return data_policy.update_settings(body, on_change=self.server.agent_tasks.cancel_all), 200
        if method == "GET" and path == "/privacy/delete-preview":
            return privacy.deletion_preview(query.get("category", "all")), 200
        if method == "POST" and path == "/privacy/delete":
            result = privacy.delete_data(body.get("category"), body.get("confirmation_phrase"),
                                         before_delete=self.server.agent_tasks.cancel_all)
            if body.get("category") == "all":
                pairing = getattr(self.server, "pairing", None)
                if pairing is not None:
                    pairing.revoke_all()
            return result, 200
        if method == "GET" and path == "/foods":
            return nutrition.list_foods(query.get("q", "")), 200
        if method == "GET" and path == "/foods/frequent":
            return nutrition.frequent_foods(), 200
        if method == "POST" and path == "/meals":
            return nutrition.create_meal(body, self.headers.get("Idempotency-Key")), 201
        if method == "GET" and path == "/meals":
            return nutrition.list_meals(query.get("date", today())), 200
        match = re.fullmatch(r"/meals/([0-9a-f]{32})", path)
        if match and method == "GET":
            return nutrition.get_meal(match[1]), 200
        if match and method == "PATCH":
            return nutrition.update_meal(match[1], body, request_id=request_id), 200
        if match and method == "POST":
            # HttpURLConnection on Android does not reliably support PATCH.
            return nutrition.update_meal(match[1], body, request_id=request_id), 200
        if match and method == "DELETE":
            return nutrition.delete_meal(match[1], body, request_id=request_id), 200
        match = re.fullmatch(r"/meals/([0-9a-f]{32})/restore", path)
        if match and method == "POST":
            return nutrition.restore_meal(match[1], body, request_id=request_id), 200
        if method == "POST" and path == "/water-logs":
            return nutrition.add_water(body, self.headers.get("Idempotency-Key")), 201
        match = re.fullmatch(r"/water-logs/days/(\d{4}-\d{2}-\d{2})", path)
        if match and method == 'GET':
            return nutrition.get_water_day(match[1]), 200
        if match and method == "PUT":
            return nutrition.set_water_total(match[1], body), 200
        if method == "POST" and path == "/food-scans":
            return food_scan.create_scan(body, self.headers.get("Idempotency-Key")), 201
        match = re.fullmatch(r"/food-scans/([0-9a-f]{32})", path)
        if match and method == "GET":
            return food_scan.get_scan(match[1]), 200
        match = re.fullmatch(r"/food-scans/([0-9a-f]{32})/confirm", path)
        if match and method == "POST":
            return food_scan.confirm_scan(match[1], body), 201
        if method == "GET" and path.startswith("/nutrition/days/"):
            day = path.rsplit("/", 1)[-1]
            return {"summary": analytics.day_summary(day), "meals": nutrition.list_meals(day)}, 200
        if method == "GET" and path == "/exercises":
            return fitness.list_exercises(), 200
        if method == "GET" and path == "/training-plans":
            personal = query.get('profile', 'false')
            require(personal in ('true', 'false'), '个人计划筛选须为 true 或 false')
            return fitness.list_plans(query.get("level"), query.get("goal_type"), personal == 'true'), 200
        if method == 'GET' and path == '/training-profile/catalog':
            return profile.training_catalog(), 200
        if method == "GET" and path == "/devices":
            return devices.connections(), 200
        if method == "POST" and path == "/devices":
            return devices.connect_device(body), 201
        if method == "GET" and path == "/devices/conflicts":
            return fitness_conflicts.list_conflicts(query.get("date"),
                query.get("status") == "all"), 200
        match = re.fullmatch(r"/devices/conflicts/([0-9a-f]{32})/resolve", path)
        if match and method == "POST":
            return fitness_conflicts.resolve_conflict(match[1], body.get("resolution")), 200
        match = re.fullmatch(r"/devices/([0-9a-f]{32})/samples", path)
        if match and method == "POST":
            return devices.import_samples(match[1], body, self.headers.get('Idempotency-Key')), 201
        match = re.fullmatch(r'/devices/([0-9a-f]{32})/body-sync', path)
        if match and method == 'GET':
            return device_body_sync.context(match[1]), 200
        match = re.fullmatch(r'/devices/([0-9a-f]{32})/body-sync/reset', path)
        if match and method == 'POST':
            return device_body_sync.reset(match[1], body, self.headers.get('Idempotency-Key')), 200
        match = re.fullmatch(r'/devices/([0-9a-f]{32})/body-history', path)
        if method == 'GET' and match:
            require('offset' not in query, '身体样本历史使用 cursor 分页')
            return device_body_history.history(match[1], query.get('limit', '20'), query.get('cursor')), 200
        match = re.fullmatch(r"/devices/([0-9a-f]{32})", path)
        if match and method == "DELETE":
            delete_history = query.get("delete_history", "false")
            if delete_history not in ("true", "false"):
                raise ApiError("VALIDATION_ERROR", "delete_history 必须为 true 或 false")
            return devices.disconnect(match[1], delete_history == "true"), 200
        if method == "GET" and path == "/training-plans/active":
            return fitness.active_plan(query.get("date")), 200
        if method == "POST" and path == "/training-plans/active/stop":
            return fitness.stop_active_plan(), 200
        match = re.fullmatch(r"/training-plans/active/sessions/([0-9a-f]{32})/replace", path)
        if match and method == "POST":
            return fitness.replace_plan_exercise(match[1], body), 200
        match = re.fullmatch(r"/training-plans/([A-Z0-9-]+)/enroll", path)
        if match and method == "POST":
            return fitness.enroll(match[1], body.get("start_date"), body.get('training_version'), self.headers.get('Idempotency-Key')), 201
        if method == 'GET' and path == '/workouts/context':
            return fitness.workout_context(), 200
        if method == "POST" and path == "/workouts":
            return fitness.create_workout(body, self.headers.get("Idempotency-Key")), 201
        if method == "POST" and path == "/workouts/estimate":
            return fitness.estimate_workout(body), 200
        match = re.fullmatch(r"/workouts/([0-9a-f]{32})/recovery", path)
        if match and method == "GET":
            return fitness_recovery.recovery_advice(match[1]), 200
        if method == "GET" and path == "/workouts":
            return fitness.list_workouts(query.get("date", today())), 200
        if method == "GET" and path.startswith("/fitness/days/"):
            day = path.rsplit("/", 1)[-1]
            return {"summary": analytics.day_summary(day), "workouts": fitness.list_workouts(day),
                    "active_plan": fitness.active_plan(day)}, 200
        if method == "POST" and path == "/recommendations/meals":
            return recommendation.recommend(body), 201
        if method == "GET" and path == "/decision-cards/today":
            polish = query.get("polish", "false").lower() == "true"
            return decision_cards.today_card(query.get("trigger", "page_open"), query.get("date"), polish=polish), 200
        match = re.fullmatch(r"/decision-cards/([0-9a-f]{32})/accept", path)
        if match and method == "POST":
            return decision_cards.accept(match[1], body), 200
        match = re.fullmatch(r"/decision-cards/([0-9a-f]{32})/dismiss", path)
        if match and method == "POST":
            return decision_cards.dismiss(match[1]), 200
        if method == "GET" and path == "/checkins/today":
            day = query.get("date")
            return {"checkin": memory_manager.get_checkin(day), "allowed_tags": list(ALLOWED_CHECKIN_TAGS)}, 200
        if method == "POST" and path == "/checkins/today":
            checkin = memory_manager.submit_checkin(body, body.get("local_date"))
            card = decision_cards.today_card("checkin_saved", checkin["local_date"])
            return {"checkin": checkin, "card": card}, 201
        if method == "GET" and path == "/memories":
            limit = int(query.get("limit", "20")) if str(query.get("limit", "20")).isdigit() else 20
            return [m.to_view() for m in memory_manager.episodic.list_recent(limit)], 200
        match = re.fullmatch(r"/memories/([0-9a-f]{32})", path)
        if match and method == "DELETE":
            return memory_manager.episodic.delete(match[1]), 200
        if method == "GET" and path == "/agent/traces":
            limit = int(query.get("limit", "20")) if str(query.get("limit", "20")).isdigit() else 20
            return trace_repository.list_recent(limit), 200
        if method == "GET" and path == "/agent/metrics":
            with connect() as db:
                card_rows = db.execute(
                    "SELECT status, COUNT(*) AS n FROM decision_cards WHERE user_id=? GROUP BY status",
                    (current_user_id(),),
                ).fetchall()
            cards_by_status = {r["status"]: int(r["n"]) for r in card_rows}
            decided = cards_by_status.get("ACCEPTED", 0) + cards_by_status.get("DISMISSED", 0)
            return {
                "cache": cache_repository.stats(),
                "traces": trace_repository.metrics(),
                "memories_count": memory_manager.episodic.count(),
                "decision_cards": {
                    "by_status": cards_by_status,
                    "acceptance_rate": round(cards_by_status.get("ACCEPTED", 0) / decided, 4) if decided else 0.0,
                },
            }, 200
        match = re.fullmatch(r'/recommendations/([0-9a-f]{32})', path)
        if match and method == 'GET':
            return recommendation.get_recommendations(match[1]), 200
        if method == "POST" and path == "/agent/chats":
            return food_chat.new_chat(), 201
        if method == 'POST' and path == '/agent/tasks':
            return self.server.agent_tasks.start(body, self.headers.get('Idempotency-Key')), 202
        match = re.fullmatch(r'/agent/tasks/([0-9a-f]{32})', path)
        if match and method == 'GET':
            return get_task(match[1]), 200
        match = re.fullmatch(r'/agent/tasks/([0-9a-f]{32})/cancel', path)
        if match and method == 'POST':
            return self.server.agent_tasks.cancel(match[1]), 200
        match = re.fullmatch(r"/agent/chats/([0-9a-f]{32})", path)
        if match and method == "GET":
            return food_chat.get_chat(match[1]), 200
        match = re.fullmatch(r"/agent/chats/([0-9a-f]{32})/messages", path)
        if match and method == "POST":
            return food_chat.send_message(match[1], body.get("content", "")), 201
        match = re.fullmatch(r"/agent/chats/([0-9a-f]{32})/accept", path)
        if match and method == "POST":
            return food_chat.accept_proposal(match[1], self.headers.get("Idempotency-Key")), 201
        match = re.fullmatch(r'/agent/chats/([0-9a-f]{32})/close', path)
        if match and method == 'POST':
            return food_chat.close_chat(match[1]), 200
        match = re.fullmatch(r"/recommendations/([0-9a-f]{32})/accept", path)
        if match and method == "POST":
            return recommendation.accept(match[1], self.headers.get("Idempotency-Key"), body.get("servings", 1)), 201
        match = re.fullmatch(r"/recommendations/([0-9a-f]{32})/feedback", path)
        if match and method == "POST":
            return recommendation.submit_feedback(match[1], body.get("feedback_type")), 200
        if method == "GET" and path.startswith("/recipes/"):
            return recommendation.recipe_detail(path.rsplit("/", 1)[-1]), 200
        if method == "GET" and path == "/analytics/energy":
            return analytics.energy_series(query.get("start", today()), query.get("end", today()),
                                           query.get("granularity", "day")), 200
        if method == "GET" and path == "/analytics/macros":
            return analytics.macro_summary(query.get("start", today()), query.get("end", today())), 200
        if method == "GET" and path == "/analytics/habits":
            return analytics.habit_summary(query.get("start", today()), query.get("end", today())), 200
        if method == "GET" and path == "/analytics/body-composition":
            return analytics.body_composition_series(query.get("start", today()), query.get("end", today())), 200
        if method == "GET" and path == "/analytics/days":
            return analytics.day_summary(query.get("date", today())), 200
        if method == "POST" and path == "/analytics/diagnostics":
            return analytics.generate_diagnosis(body.get("start", today()), body.get("end", today())), 201
        if method == "GET" and path == "/analytics/diagnostics":
            return analytics.diagnosis_history(query.get("start", today()), query.get("end", today())), 200
        if method == "GET" and path == "/articles":
            with connect() as db:
                return public_articles([dict(r) for r in db.execute("""SELECT id,source,source_url,title,summary,cover_url,published_at
                    FROM articles WHERE status='VISIBLE' AND (expires_at IS NULL OR datetime(expires_at)>CURRENT_TIMESTAMP)
                    ORDER BY priority DESC, published_at DESC LIMIT 30""")])[:10], 200
        if method == "POST" and path == "/articles/refresh":
            return refresh_feed(), 200
        match = re.fullmatch(r"/articles/([0-9a-f]{32})/moderation", path)
        if method == "PATCH" and match:
            status = body.get("status")
            priority = body.get("priority")
            if status not in ("VISIBLE", "HIDDEN") or type(priority) is not int or not 0 <= priority <= 100:
                raise ApiError("VALIDATION_ERROR", "可见状态或优先级无效")
            with transaction() as db:
                updated = db.execute("UPDATE articles SET status=?,priority=? WHERE id=?",
                                     (status, priority, match[1]))
                if updated.rowcount == 0:
                    raise ApiError("NOT_FOUND", "文章不存在", 404)
                return dict(db.execute("SELECT id,status,priority FROM articles WHERE id=?", (match[1],)).fetchone()), 200
        raise ApiError("NOT_FOUND", "接口不存在", 404)


class NutriPulseServer(ThreadingHTTPServer):
    def __init__(self, address, handler=Handler, config: ServerConfig | None = None):
        super().__init__(address, handler)
        self.config = config or ServerConfig.from_env()
        self.agent_tasks = AgentTasks()
        self.agent_tasks.recover()
        data_policy.cleanup_expired()

    def server_close(self):
        self.agent_tasks.close()
        with POLICY_LOCK:
            chat_memory.clear_all()
        super().server_close()


def serve():
    config = ServerConfig.from_env()
    config.validate()
    migrate()
    seed()
    server = NutriPulseServer((config.host, config.port), config=config)
    server.pairing = PairingManager()
    pair_code = server.pairing.issue_code()
    start_feed_worker()
    start_backup_worker()
    retention_stop = start_retention_worker()
    outbox_stop, outbox_thread = start_outbox_worker()
    print(f"NutriPulse listening on http://{config.host}:{config.port} (mode={config.mode})", flush=True)
    if config.public_url:
        print(f"Public HTTPS endpoint: {config.public_url}", flush=True)
    print(f"One-time pairing code (10 minutes): {pair_code['code']}", flush=True)
    try:
        server.serve_forever()
    finally:
        outbox_stop.set()
        outbox_thread.join()
        retention_stop.set()
        server.server_close()
