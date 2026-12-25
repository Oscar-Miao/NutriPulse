"""Opaque edit versions also fence off forms opened before personal-data erasure."""
import re

from app.shared.errors import require
from app.shared.util import current_user_id


def expected_version(data: dict) -> str:
    value = data.get('version')
    require(isinstance(value, str) and
            re.fullmatch(r'[1-9][0-9]{0,18}:(?:0|[1-9][0-9]{0,18})', value) is not None,
            '请提交读取记录时的有效版本')
    return value


def resource_version(db, revision: int) -> str:
    epoch = db.execute('SELECT version FROM privacy_settings WHERE user_id=?', (current_user_id(),)).fetchone()[0]
    return f'{epoch}:{revision}'
