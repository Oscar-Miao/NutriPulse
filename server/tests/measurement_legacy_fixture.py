"""Create a genuine pre-038 synthetic DB, then upgrade preserved duplicates."""
import os
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from app.infrastructure.db import database
from app.infrastructure.db.database import connect, migrate
from app.infrastructure.db.seed import seed


@contextmanager
def legacy_measurements(rows):
    with tempfile.TemporaryDirectory() as directory:
        folder = Path(directory)
        old = folder / 'migrations'
        old.mkdir()
        for migration in database.MIGRATIONS.glob('*.sql'):
            if migration.name < '038':
                shutil.copyfile(migration, old / migration.name)
        with patch.dict(os.environ, {'NUTRIPULSE_DB': str(folder / 'legacy.sqlite3')}):
            with patch.object(database, 'MIGRATIONS', old):
                migrate()
                with connect() as db:
                    for row in rows:
                        db.execute('''INSERT INTO body_measurements(id,user_id,measured_at,weight_kg,
                            body_fat_pct,waist_cm,source_type) VALUES (?,'local-user',?,?,?,?,?)''',
                            (row['id'], row['measured_at'], row.get('weight_kg', 70), row.get('body_fat_pct', 20),
                             row.get('waist_cm', 80), row.get('source_type', 'manual')))
            migrate()
            seed()
            yield
