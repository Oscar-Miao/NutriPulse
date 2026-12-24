"""Authoritative sharing permission and revocable outbound connections."""
from __future__ import annotations

import socket
from threading import Event, RLock

from app.infrastructure.db.database import connect
from app.shared.errors import ApiError
from app.shared.observability import log_failure
from app.shared.util import current_user_id


POLICY_LOCK = RLock()
_active: set['SharingLease'] = set()


def policy_row(db) -> dict:
    row = dict(db.execute('SELECT * FROM privacy_settings WHERE user_id=?', (current_user_id(),)).fetchone())
    row['agent_sharing_enabled'] = bool(row['agent_sharing_enabled'])
    return row


def sharing_enabled() -> bool:
    with POLICY_LOCK, connect() as db:
        return policy_row(db)['agent_sharing_enabled']


def check_policy_version(db, expected: int) -> None:
    if policy_row(db)['version'] != expected:
        raise ApiError('VERSION_CONFLICT', '隐私设置或个人数据已改变，请重新读取后再操作', 409)


class SharingLease:
    def __init__(self):
        self.revoked = Event()
        self.transport: socket.socket | None = None

    def __enter__(self):
        with POLICY_LOCK, connect() as db:
            if not policy_row(db)['agent_sharing_enabled']:
                raise ApiError('AGENT_SHARING_DISABLED', '联网 AI 共享已关闭，可在个人隐私设置中开启', 403)
            _active.add(self)
        return self

    def check(self) -> None:
        if self.revoked.is_set():
            raise ApiError('AGENT_SHARING_DISABLED', '联网 AI 共享已关闭，本次调用已终止', 403)

    def bind(self, transport: socket.socket) -> None:
        with POLICY_LOCK:
            self.check()
            self.transport = transport

    def __exit__(self, *args):
        with POLICY_LOCK:
            self.transport = None
            _active.discard(self)


def revoke_sharing_locked() -> list[socket.socket]:
    """Called under POLICY_LOCK after saving the disabled policy."""
    transports = []
    for lease in _active:
        lease.revoked.set()
        if lease.transport is not None:
            transports.append(lease.transport)
            lease.transport = None
    return transports


def close_revoked(transports: list[socket.socket]) -> None:
    for transport in transports:
        try:
            transport.shutdown(socket.SHUT_RDWR)
        except OSError as error:
            log_failure('Sharing revocation encountered an already closed connection', error)
        finally:
            transport.close()
