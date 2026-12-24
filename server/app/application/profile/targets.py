"""Read date-effective targets without reviving suspended calculations."""
from datetime import datetime
from zoneinfo import ZoneInfo

from app.shared.util import current_user_id


def targets_in_range(db, start: str, end: str) -> list[dict]:
    timezone = ZoneInfo(db.execute('SELECT timezone FROM users WHERE id=?', (current_user_id(),)).fetchone()[0])
    rows = [dict(row) for row in db.execute('''SELECT * FROM nutrition_targets
        WHERE user_id=? AND effective_from<=? AND (effective_to IS NULL OR effective_to>=?)
        ORDER BY effective_from DESC,rowid DESC''', (current_user_id(), end, start))]
    for row in rows:
        row['suspended_from'] = datetime.fromisoformat(row['suspended_at']).astimezone(timezone).date().isoformat() \
            if row['suspended_at'] else None
    return rows


def target_on(rows: list[dict], day: str) -> dict | None:
    return next((row for row in rows if row['effective_from'] <= day
                 and (row['effective_to'] is None or row['effective_to'] >= day)
                 and (row['suspended_from'] is None or day < row['suspended_from'])), None)
