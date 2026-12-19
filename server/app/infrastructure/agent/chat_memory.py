"""Ephemeral chat context/results; all access is serialized by POLICY_LOCK.

No user text is written to SQLite when conversation retention is disabled.
An idle context expires after 30 minutes and is removed on close or acceptance.
"""
from __future__ import annotations

import time


IDLE_SECONDS = 30 * 60
_chats: dict[str, tuple[float, list[dict]]] = {}
_results: dict[str, tuple[float, str, dict]] = {}


def messages(chat_id: str) -> list[dict] | None:
    entry = _chats.get(chat_id)
    if entry is None:
        return None
    if entry[0] <= time.monotonic():
        clear_chat(chat_id)
        return None
    return list(entry[1])


def put_messages(chat_id: str, rows: list[dict]) -> None:
    _chats[chat_id] = (time.monotonic() + IDLE_SECONDS, rows)


def put_result(task_id: str, chat_id: str, result: dict) -> None:
    _results[task_id] = (time.monotonic() + IDLE_SECONDS, chat_id, result)


def result(task_id: str) -> dict | None:
    entry = _results.get(task_id)
    if entry is None:
        return None
    if entry[0] <= time.monotonic():
        del _results[task_id]
        return None
    return entry[2]


def clear_chat(chat_id: str) -> None:
    _chats.pop(chat_id, None)
    for key in [key for key, entry in _results.items() if entry[1] == chat_id]:
        del _results[key]


def clear_all() -> None:
    _chats.clear()
    _results.clear()


def expire() -> None:
    now = time.monotonic()
    for chat_id in [key for key, entry in _chats.items() if entry[0] <= now]:
        clear_chat(chat_id)
    for task_id in [key for key, entry in _results.items() if entry[0] <= now]:
        del _results[task_id]
