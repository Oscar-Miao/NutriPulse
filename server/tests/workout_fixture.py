"""Current workout contract for existing disposable ledger/scenario fixtures.

Preparation mutates the fixture body once so a retry retains the original
privacy/session versions, including after the plan day changes state.
Contract rejection tests call the application/HTTP boundary directly.
"""
from app.application.fitness import service
from app.infrastructure.db.database import connect
from app.shared.util import new_id


def prepare_workout(data: dict) -> dict:
    data.setdefault('version', service.workout_context()['version'])
    if data.get('plan_session_id') is not None and 'session_version' not in data:
        with connect() as db:
            row = db.execute('SELECT * FROM plan_session_instances WHERE id=?', (data['plan_session_id'],)).fetchone()
        if row is not None:
            data['session_version'] = service._session_dict(row)['session_version']
    return data


def save_workout(data: dict, key: str | None = None) -> dict:
    return service.create_workout(prepare_workout(data), key or new_id())
