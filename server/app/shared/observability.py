"""Bounded, redacted request diagnostics for the single-user local server."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
from threading import Lock
from traceback import walk_tb

from app.shared.errors import ApiError


_MAX_EVENTS = 500
_events: deque[dict] = deque(maxlen=_MAX_EVENTS)
_lock = Lock()
_logger = logging.getLogger(__name__)


def _prune_expired() -> None:
    cutoff = datetime.now(timezone.utc) - timedelta(days=14)
    fresh = [event for event in _events if datetime.fromisoformat(event['at']) > cutoff]
    _events.clear()
    _events.extend(fresh)
_modules = {
    "profile": "profile", "training-profile": "profile", "measurements": "profile",
    "goals": "profile", "preferences": "profile", "privacy": "privacy",
    "foods": "nutrition", "meals": "nutrition", "water-logs": "nutrition",
    "food-scans": "nutrition", "nutrition": "nutrition",
    "exercises": "fitness", "training-plans": "fitness", "workouts": "fitness",
    "fitness": "fitness", "devices": "devices",
    "recommendations": "recommendation", "recipes": "recommendation",
    "agent": "agent", "analytics": "analytics", "reports": "analytics",
    "articles": "content", "diagnostics": "diagnostics", "health": "health",
    "auth": "auth",
}


def log_failure(context: str, error: BaseException, *, request_id: str | None = None) -> None:
    """Keep exception types and call sites without messages, locals or private paths."""
    failures = []
    while error is not None:
        failure = {
            "type": type(error).__name__,
            "frames": [{"file": Path(frame.f_code.co_filename).name,
                        "function": frame.f_code.co_name, "line": line}
                       for frame, line in walk_tb(error.__traceback__)],
        }
        if isinstance(error, ApiError):
            failure["code"] = error.code
        failures.append(failure)
        error = error.__cause__ if error.__cause__ is not None else (
            None if error.__suppress_context__ else error.__context__)
    _logger.error("%s request_id=%s failures=%s", context, request_id, failures)


def module_for_path(path: str) -> str:
    """Classify paths without retaining identifiers, query strings or user text."""
    if path.startswith("/api/v1/"):
        path = path[len("/api/v1/"):]
    return _modules.get(path.strip("/").split("/", 1)[0], "unknown")


def record_request(request_id: str, method: str, path: str, status: int,
                   duration_ms: float, error_code: str | None = None,
                   exception_type: str | None = None) -> None:
    event = {
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "request_id": request_id,
        "method": method,
        "module": module_for_path(path),
        "status": status,
        "duration_ms": round(duration_ms, 1),
        "error_code": error_code,
        "exception_type": exception_type,
    }
    with _lock:
        _prune_expired()
        _events.append(event)


def recent_requests(limit: int = 100) -> dict:
    if type(limit) is not int or not 1 <= limit <= _MAX_EVENTS:
        raise ValueError("limit must be between 1 and 500")
    with _lock:
        _prune_expired()
        entries = [event.copy() for event in list(_events)[-limit:]]
        retained = len(_events)
    entries.reverse()
    return {"events": entries, "retained": retained, "capacity": _MAX_EVENTS,
            "scope": "current_process_only"}
