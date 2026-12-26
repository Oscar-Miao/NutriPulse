"""Multi-user authentication, admin approval workflow, and per-user daily AI quota management."""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
from datetime import datetime, timedelta, timezone

from app.infrastructure.db.database import connect, transaction
from app.infrastructure.llm.cache import CacheRepository
from app.shared.errors import ApiError, require
from app.shared.util import DEFAULT_USER_ID, current_user_id, new_id, today, utc_now


USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")
SESSION_TTL_DAYS = 30
ESTIMATED_RMB_PER_CALL = 0.002  # Conservative DeepSeek Flash estimate per structured request


def hash_password(password: str, salt: bytes | None = None) -> str:
    raw_salt = salt or secrets.token_bytes(16)
    derived = hashlib.scrypt(password.encode("utf-8"), salt=raw_salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${raw_salt.hex()}${derived.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, salt_hex, digest_hex = stored.split("$", 2)
        if scheme != "scrypt":
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
        actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def _token_hash(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


class QuotaService:
    """Enforces per-user daily real LLM call quotas while keeping cache hits free."""

    @staticmethod
    def _ensure_tables(db) -> None:
        db.execute(
            """CREATE TABLE IF NOT EXISTS ai_usage_daily (
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                local_date TEXT NOT NULL,
                llm_calls INTEGER NOT NULL DEFAULT 0,
                cache_hits INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (user_id, local_date)
            )"""
        )

    def usage_summary(self, user_id: str | None = None, day: str | None = None) -> dict:
        uid = user_id or current_user_id()
        target_day = day or today()
        with connect() as db:
            self._ensure_tables(db)
            acct = db.execute(
                "SELECT daily_ai_quota, role, status FROM user_accounts WHERE user_id=?",
                (uid,),
            ).fetchone()
            quota = int(acct["daily_ai_quota"]) if acct is not None else 200
            row = db.execute(
                "SELECT llm_calls, cache_hits FROM ai_usage_daily WHERE user_id=? AND local_date=?",
                (uid, target_day),
            ).fetchone()
            tot = db.execute(
                "SELECT COALESCE(SUM(llm_calls), 0) AS calls, COALESCE(SUM(cache_hits), 0) AS hits "
                "FROM ai_usage_daily WHERE user_id=?",
                (uid,),
            ).fetchone()
        used_today = int(row["llm_calls"]) if row else 0
        cache_today = int(row["cache_hits"]) if row else 0
        return {
            "local_date": target_day,
            "daily_ai_quota": quota,
            "used_today": used_today,
            "remaining_today": max(0, quota - used_today),
            "cache_hits_today": cache_today,
            "used_total": int(tot["calls"] or 0),
            "cache_hits_total": int(tot["hits"] or 0),
        }

    def check_and_consume(self, user_id: str | None = None, day: str | None = None) -> dict:
        """Atomically verify remaining daily quota and consume 1 real LLM call unit."""
        uid = user_id or current_user_id()
        target_day = day or today()
        stamp = utc_now()
        with transaction() as db:
            self._ensure_tables(db)
            acct = db.execute(
                "SELECT daily_ai_quota, status FROM user_accounts WHERE user_id=?",
                (uid,),
            ).fetchone()
            if acct is None:
                return {"enforced": False}
            if acct["status"] != "ACTIVE":
                raise ApiError("ACCOUNT_DISABLED", "账号未启用，无法调用 AI 服务", 403)
            quota = int(acct["daily_ai_quota"])
            db.execute(
                """INSERT INTO ai_usage_daily(user_id, local_date, llm_calls, cache_hits, updated_at)
                   VALUES (?, ?, 0, 0, ?)
                   ON CONFLICT(user_id, local_date) DO NOTHING""",
                (uid, target_day, stamp),
            )
            row = db.execute(
                "SELECT llm_calls FROM ai_usage_daily WHERE user_id=? AND local_date=?",
                (uid, target_day),
            ).fetchone()
            used = int(row["llm_calls"]) if row else 0
            if used >= quota:
                raise ApiError(
                    "AI_QUOTA_EXCEEDED",
                    f"今日 AI 额度已用完（{used}/{quota} 次），请联系管理员提升额度或明日再试",
                    429,
                )
            db.execute(
                "UPDATE ai_usage_daily SET llm_calls = llm_calls + 1, updated_at=? WHERE user_id=? AND local_date=?",
                (stamp, uid, target_day),
            )
        return {"enforced": True, "used_today": used + 1, "daily_ai_quota": quota}

    def record_cache_hit(self, user_id: str | None = None, day: str | None = None) -> None:
        uid = user_id or current_user_id()
        target_day = day or today()
        stamp = utc_now()
        with transaction() as db:
            self._ensure_tables(db)
            exists = db.execute("SELECT 1 FROM users WHERE id=?", (uid,)).fetchone()
            if exists is None:
                return
            db.execute(
                """INSERT INTO ai_usage_daily(user_id, local_date, llm_calls, cache_hits, updated_at)
                   VALUES (?, ?, 0, 1, ?)
                   ON CONFLICT(user_id, local_date) DO UPDATE SET
                       cache_hits = ai_usage_daily.cache_hits + 1,
                       updated_at = excluded.updated_at""",
                (uid, target_day, stamp),
            )


class AuthService:
    """Handles user registration, admin approval, login/logout sessions, and admin management."""

    def __init__(self, quota_service: QuotaService | None = None):
        self.quota = quota_service or QuotaService()

    def ensure_default_admin(self) -> None:
        """Ensure the seeded local-user has an active admin login account, syncing password if rotated via env."""
        admin_username = os.environ.get("NUTRIPULSE_ADMIN_USERNAME", "admin").strip() or "admin"
        env_password = os.environ.get("NUTRIPULSE_ADMIN_PASSWORD", "").strip()
        admin_password = env_password or "admin123456"
        stamp = utc_now()
        with transaction() as db:
            has_table = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='user_accounts'"
            ).fetchone()
            if has_table is None:
                return
            existing = db.execute(
                "SELECT user_id, username, password_hash FROM user_accounts WHERE role='admin' LIMIT 1"
            ).fetchone()
            if existing is not None:
                if env_password and not verify_password(env_password, existing["password_hash"]):
                    db.execute(
                        "UPDATE user_accounts SET password_hash=?, updated_at=? WHERE user_id=?",
                        (hash_password(env_password), stamp, existing["user_id"]),
                    )
                    db.execute(
                        "UPDATE user_sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL",
                        (stamp, existing["user_id"]),
                    )
                return
            user = db.execute("SELECT id FROM users WHERE id=?", (DEFAULT_USER_ID,)).fetchone()
            if user is None:
                return
            db.execute(
                """INSERT OR IGNORE INTO user_accounts(
                    user_id, username, password_hash, role, status, daily_ai_quota, note, reviewed_by, reviewed_at, created_at, updated_at
                ) VALUES (?, ?, ?, 'admin', 'ACTIVE', 200, '系统默认管理员', 'system', ?, ?, ?)""",
                (DEFAULT_USER_ID, admin_username, hash_password(admin_password), stamp, stamp, stamp),
            )

    def revoke_all_sessions(self) -> int:
        """Revoke all active sessions across all users (e.g. after security credential rotation)."""
        stamp = utc_now()
        with transaction() as db:
            return db.execute(
                "UPDATE user_sessions SET revoked_at=? WHERE revoked_at IS NULL",
                (stamp,),
            ).rowcount

    def register(self, data: dict) -> dict:
        username = str(data.get("username") or "").strip()
        password = str(data.get("password") or "")
        display_name = str(data.get("display_name") or username).strip()
        note = str(data.get("note") or "").strip()

        require(USERNAME_RE.fullmatch(username) is not None, "用户名须为 3-32 位字母、数字、下划线或点号")
        require(6 <= len(password) <= 128, "密码长度须在 6-128 位之间")
        require(1 <= len(display_name) <= 32, "昵称长度须在 1-32 字之间")
        require(len(note) <= 200, "申请备注不能超过 200 字")

        default_quota = int(os.environ.get("NUTRIPULSE_DEFAULT_DAILY_AI_QUOTA", "20") or "20")
        user_id = new_id()
        stamp = utc_now()

        with transaction() as db:
            dup = db.execute("SELECT 1 FROM user_accounts WHERE username=?", (username,)).fetchone()
            if dup is not None:
                raise ApiError("USERNAME_TAKEN", "该用户名已被注册，请更换用户名", 409)
            db.execute(
                "INSERT INTO users(id, display_name, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (user_id, display_name, stamp, stamp),
            )
            db.execute("INSERT INTO profiles(user_id, updated_at) VALUES (?, ?)", (user_id, stamp))
            db.execute("INSERT INTO training_profiles(user_id, updated_at) VALUES (?, ?)", (user_id, stamp))
            db.execute(
                "INSERT INTO privacy_settings(user_id, agent_sharing_enabled, updated_at) VALUES (?, 1, ?)",
                (user_id, stamp),
            )
            db.execute(
                """INSERT INTO user_accounts(
                    user_id, username, password_hash, role, status, daily_ai_quota, note, created_at, updated_at
                ) VALUES (?, ?, ?, 'user', 'PENDING', ?, ?, ?, ?)""",
                (user_id, username, hash_password(password), max(0, default_quota), note, stamp, stamp),
            )

        return {
            "user_id": user_id,
            "username": username,
            "display_name": display_name,
            "status": "PENDING",
            "daily_ai_quota": max(0, default_quota),
            "message": "注册申请已提交，请等待管理员审批通过后登录",
        }

    def login(self, data: dict) -> dict:
        username = str(data.get("username") or "").strip()
        password = str(data.get("password") or "")
        require(bool(username) and bool(password), "请输入用户名和密码")

        with connect() as db:
            row = db.execute(
                """SELECT a.*, u.display_name FROM user_accounts a
                   JOIN users u ON u.id = a.user_id
                   WHERE a.username=?""",
                (username,),
            ).fetchone()
        if row is None or not verify_password(password, row["password_hash"]):
            raise ApiError("INVALID_CREDENTIALS", "用户名或密码错误", 401)

        status = row["status"]
        if status == "PENDING":
            raise ApiError("ACCOUNT_PENDING", "账号正在等待管理员审核，批准后即可登录", 403)
        if status == "REJECTED":
            raise ApiError("ACCOUNT_REJECTED", "注册申请未通过管理员审核", 403)
        if status != "ACTIVE":
            raise ApiError("ACCOUNT_DISABLED", "账号已被管理员禁用，请联系管理员", 403)

        raw_token = secrets.token_urlsafe(32)
        expires_at = (
            (datetime.now(timezone.utc) + timedelta(days=SESSION_TTL_DAYS))
            .replace(microsecond=0)
            .isoformat()
            .replace("+00:00", "Z")
        )
        with transaction() as db:
            db.execute(
                "INSERT INTO user_sessions(token_hash, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
                (_token_hash(raw_token), row["user_id"], utc_now(), expires_at),
            )
        usage = self.quota.usage_summary(row["user_id"])
        return {
            "access_token": raw_token,
            "token_type": "Bearer",
            "expires_at": expires_at,
            "user": {
                "user_id": row["user_id"],
                "username": row["username"],
                "display_name": row["display_name"],
                "role": row["role"],
                "status": row["status"],
                "quota": usage,
            },
        }

    def resolve_session(self, authorization: str) -> dict | None:
        if not authorization.startswith("Bearer "):
            return None
        raw_token = authorization[len("Bearer ") :].strip()
        if not raw_token:
            return None
        with connect() as db:
            row = db.execute(
                """SELECT s.user_id, s.expires_at, s.revoked_at, a.username, a.role, a.status,
                          a.daily_ai_quota, u.display_name
                   FROM user_sessions s
                   JOIN user_accounts a ON a.user_id = s.user_id
                   JOIN users u ON u.id = s.user_id
                   WHERE s.token_hash=?""",
                (_token_hash(raw_token),),
            ).fetchone()
        if row is None or row["revoked_at"] is not None:
            return None
        if row["expires_at"] <= utc_now() or row["status"] != "ACTIVE":
            return None
        return {
            "user_id": row["user_id"],
            "username": row["username"],
            "display_name": row["display_name"],
            "role": row["role"],
            "status": row["status"],
            "daily_ai_quota": int(row["daily_ai_quota"]),
        }

    def logout(self, authorization: str) -> dict:
        if authorization.startswith("Bearer "):
            raw_token = authorization[len("Bearer ") :].strip()
            if raw_token:
                with transaction() as db:
                    db.execute(
                        "UPDATE user_sessions SET revoked_at=? WHERE token_hash=? AND revoked_at IS NULL",
                        (utc_now(), _token_hash(raw_token)),
                    )
        return {"logged_out": True}

    def me(self, user_id: str | None = None) -> dict:
        uid = user_id or current_user_id()
        with connect() as db:
            row = db.execute(
                """SELECT a.user_id, a.username, a.role, a.status, a.daily_ai_quota, a.created_at, u.display_name
                   FROM user_accounts a JOIN users u ON u.id = a.user_id
                   WHERE a.user_id=?""",
                (uid,),
            ).fetchone()
        usage = self.quota.usage_summary(uid)
        if row is None:
            return {
                "user_id": uid,
                "username": "local",
                "display_name": "本地用户",
                "role": "admin" if uid == DEFAULT_USER_ID else "user",
                "status": "ACTIVE",
                "quota": usage,
            }
        return {
            "user_id": row["user_id"],
            "username": row["username"],
            "display_name": row["display_name"],
            "role": row["role"],
            "status": row["status"],
            "created_at": row["created_at"],
            "quota": usage,
        }

    # ---------- Admin Management ----------

    def require_admin(self, user_id: str | None = None) -> dict:
        info = self.me(user_id)
        if info["role"] != "admin":
            raise ApiError("FORBIDDEN", "此操作仅限管理员执行", 403)
        return info

    def admin_overview(self) -> dict:
        self.require_admin()
        day = today()
        with connect() as db:
            counts = {
                r["status"]: int(r["n"])
                for r in db.execute("SELECT status, COUNT(*) AS n FROM user_accounts GROUP BY status")
            }
            today_usage = db.execute(
                "SELECT COALESCE(SUM(llm_calls), 0) AS calls, COALESCE(SUM(cache_hits), 0) AS hits "
                "FROM ai_usage_daily WHERE local_date=?",
                (day,),
            ).fetchone()
            total_usage = db.execute(
                "SELECT COALESCE(SUM(llm_calls), 0) AS calls, COALESCE(SUM(cache_hits), 0) AS hits "
                "FROM ai_usage_daily"
            ).fetchone()
        today_calls = int(today_usage["calls"] or 0)
        today_hits = int(today_usage["hits"] or 0)
        total_calls = int(total_usage["calls"] or 0)
        total_hits = int(total_usage["hits"] or 0)
        return {
            "local_date": day,
            "users": {
                "total": sum(counts.values()),
                "pending": counts.get("PENDING", 0),
                "active": counts.get("ACTIVE", 0),
                "disabled": counts.get("DISABLED", 0),
                "rejected": counts.get("REJECTED", 0),
            },
            "ai_usage": {
                "today_llm_calls": today_calls,
                "today_cache_hits": today_hits,
                "total_llm_calls": total_calls,
                "total_cache_hits": total_hits,
                "estimated_total_rmb": round(total_calls * ESTIMATED_RMB_PER_CALL, 4),
            },
            "cache": CacheRepository().stats(),
        }

    def admin_list_users(self, status_filter: str | None = None) -> list[dict]:
        self.require_admin()
        day = today()
        where = ""
        params: list = [day]
        if status_filter and status_filter in ("PENDING", "ACTIVE", "REJECTED", "DISABLED"):
            where = "WHERE a.status = ?"
            params.append(status_filter)
        with connect() as db:
            rows = db.execute(
                f"""SELECT a.user_id, a.username, u.display_name, a.role, a.status, a.daily_ai_quota,
                           a.note, a.reviewed_by, a.reviewed_at, a.created_at,
                           COALESCE(d.llm_calls, 0) AS used_today,
                           COALESCE(d.cache_hits, 0) AS cache_hits_today,
                           COALESCE((SELECT SUM(llm_calls) FROM ai_usage_daily t WHERE t.user_id = a.user_id), 0) AS used_total
                    FROM user_accounts a
                    JOIN users u ON u.id = a.user_id
                    LEFT JOIN ai_usage_daily d ON d.user_id = a.user_id AND d.local_date = ?
                    {where}
                    ORDER BY CASE a.status WHEN 'PENDING' THEN 0 WHEN 'ACTIVE' THEN 1 ELSE 2 END, a.created_at DESC""",
                params,
            ).fetchall()
        return [
            {
                "user_id": r["user_id"],
                "username": r["username"],
                "display_name": r["display_name"],
                "role": r["role"],
                "status": r["status"],
                "daily_ai_quota": int(r["daily_ai_quota"]),
                "used_today": int(r["used_today"]),
                "remaining_today": max(0, int(r["daily_ai_quota"]) - int(r["used_today"])),
                "cache_hits_today": int(r["cache_hits_today"]),
                "used_total": int(r["used_total"]),
                "note": r["note"],
                "reviewed_by": r["reviewed_by"],
                "reviewed_at": r["reviewed_at"],
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    def admin_approve(self, target_user_id: str, data: dict | None = None) -> dict:
        admin = self.require_admin()
        data = data or {}
        quota = data.get("daily_ai_quota")
        if quota is not None:
            require(type(quota) is int and 0 <= quota <= 10000, "每日 AI 额度须为 0-10000 的整数")
        stamp = utc_now()
        with transaction() as db:
            row = db.execute("SELECT user_id, daily_ai_quota FROM user_accounts WHERE user_id=?", (target_user_id,)).fetchone()
            if row is None:
                raise ApiError("NOT_FOUND", "用户不存在", 404)
            new_quota = int(row["daily_ai_quota"]) if quota is None else quota
            db.execute(
                """UPDATE user_accounts
                   SET status='ACTIVE', daily_ai_quota=?, reviewed_by=?, reviewed_at=?, updated_at=?
                   WHERE user_id=?""",
                (new_quota, admin["username"], stamp, stamp, target_user_id),
            )
        return self.me(target_user_id)

    def admin_reject(self, target_user_id: str) -> dict:
        admin = self.require_admin()
        require(target_user_id != admin["user_id"], "不能拒绝当前管理员账号")
        stamp = utc_now()
        with transaction() as db:
            updated = db.execute(
                """UPDATE user_accounts
                   SET status='REJECTED', reviewed_by=?, reviewed_at=?, updated_at=?
                   WHERE user_id=?""",
                (admin["username"], stamp, stamp, target_user_id),
            ).rowcount
            if updated == 0:
                raise ApiError("NOT_FOUND", "用户不存在", 404)
            db.execute("UPDATE user_sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL", (stamp, target_user_id))
        return self.me(target_user_id)

    def admin_update_user(self, target_user_id: str, data: dict) -> dict:
        admin = self.require_admin()
        status = data.get("status")
        quota = data.get("daily_ai_quota")
        role = data.get("role")

        if status is not None:
            require(status in ("PENDING", "ACTIVE", "REJECTED", "DISABLED"), "账号状态无效")
            if target_user_id == admin["user_id"] and status != "ACTIVE":
                raise ApiError("VALIDATION_ERROR", "不能禁用当前正在使用的管理员账号", 400)
        if quota is not None:
            require(type(quota) is int and 0 <= quota <= 10000, "每日 AI 额度须为 0-10000 的整数")
        if role is not None:
            require(role in ("admin", "user"), "用户角色无效")
            if target_user_id == admin["user_id"] and role != "admin":
                raise ApiError("VALIDATION_ERROR", "不能取消当前管理员自身的权限", 400)

        stamp = utc_now()
        with transaction() as db:
            row = db.execute("SELECT * FROM user_accounts WHERE user_id=?", (target_user_id,)).fetchone()
            if row is None:
                raise ApiError("NOT_FOUND", "用户不存在", 404)
            new_status = status or row["status"]
            new_quota = int(row["daily_ai_quota"]) if quota is None else quota
            new_role = role or row["role"]
            db.execute(
                """UPDATE user_accounts
                   SET status=?, daily_ai_quota=?, role=?, reviewed_by=?, reviewed_at=?, updated_at=?
                   WHERE user_id=?""",
                (new_status, new_quota, new_role, admin["username"], stamp, stamp, target_user_id),
            )
            if new_status != "ACTIVE":
                db.execute(
                    "UPDATE user_sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL",
                    (stamp, target_user_id),
                )
        return self.me(target_user_id)
