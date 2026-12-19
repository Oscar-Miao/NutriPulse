"""Timezone-aware measurement clocks, preserving up to nanosecond precision."""
import re
from datetime import datetime, timedelta, timezone

EPOCH = datetime(1, 1, 1, tzinfo=timezone.utc)
PATTERN = re.compile(r'\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}:\d{2}(?:[.,]([0-9]{1,9}))?(?:Z|[+-]\d{2}:\d{2})')


def measurement_time_ns(value) -> int | None:
    # Raw SQLite/device/legacy values are an independent input boundary.
    # Unknown clocks retain their original text; no local timezone is assigned.
    match = PATTERN.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        return None
    try:
        moment = datetime.fromisoformat(value).astimezone(timezone.utc)
        delta = moment - EPOCH
        remainder = int((match[1] or '').ljust(9, '0')) % 1000
        return (delta.days * 86400 + delta.seconds) * 1_000_000_000 + delta.microseconds * 1000 + remainder
    except (ValueError, OverflowError):
        return None


def measurement_time_key(value) -> str | None:
    instant = measurement_time_ns(value)
    # A fixed-width stored TEXT key fits the whole datetime range in SQLite,
    # including pre-1970 values, without float or signed-int64 truncation.
    return f'{instant:021d}' if instant is not None else None


def format_measurement_time(instant: int) -> str:
    micros, remainder = divmod(instant, 1000)
    moment = EPOCH + timedelta(microseconds=micros)
    if remainder:
        return moment.isoformat(timespec='seconds')[:-6] + f'.{moment.microsecond * 1000 + remainder:09d}+00:00'
    return moment.isoformat()


def normalized_measurement_time(value) -> str | None:
    instant = measurement_time_ns(value)
    return format_measurement_time(instant) if instant is not None else None
