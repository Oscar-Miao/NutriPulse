"""Inspect/deliver/requeue Outbox events in an explicitly named existing DB."""
import argparse
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.infrastructure.db.database import connect
from app.workers.outbox import process_one, requeue_dead


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', required=True, type=Path, help='Existing migrated SQLite database; no default personal DB')
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('status')
    drain = commands.add_parser('drain')
    drain.add_argument('--limit', type=int, default=100, help='Maximum due events to attempt (1–10000)')
    replay = commands.add_parser('requeue')
    replay.add_argument('event_id')
    args = parser.parse_args()
    if not args.db.is_file():
        parser.error('--db must identify an existing database file')
    if args.command == 'drain' and not 1 <= args.limit <= 10000:
        parser.error('--limit must be 1–10000')
    os.environ['NUTRIPULSE_DB'] = str(args.db.resolve())
    if args.command == 'status':
        with connect() as db:
            result = {'counts': {row['status']: row['n'] for row in db.execute(
                'SELECT status,COUNT(*) AS n FROM outbox_events GROUP BY status')},
                'dead': [dict(row) for row in db.execute('''SELECT id,event_type,retry_count,last_error_code,
                    last_error_type FROM outbox_events WHERE status='DEAD' ORDER BY rowid LIMIT 20''')]}
    elif args.command == 'drain':
        result = []
        for _ in range(args.limit):
            delivery = process_one()
            if delivery is None:
                break
            result.append(delivery)
    else:
        result = requeue_dead(args.event_id)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
