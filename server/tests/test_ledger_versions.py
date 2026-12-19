import os
import shutil
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from app.application.analytics.service import day_summary
from app.application.nutrition.service import (add_water, create_meal, delete_meal, get_meal,
    get_water_day, restore_meal, set_water_total, update_meal)
from app.application.profile.privacy import delete_data, export_data
from app.infrastructure.db import database
from app.infrastructure.db.database import connect, migrate
from app.infrastructure.db.seed import seed
from app.shared.errors import ApiError
from app.shared.util import today


class LedgerVersionTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'versions.sqlite3')})
        self.environment.start()
        migrate()
        seed()

    def tearDown(self):
        self.environment.stop()
        self.temp.cleanup()

    def meal(self):
        return create_meal({'meal_type': 'lunch', 'items': [self.item('original', 100)]})

    def item(self, name, kcal):
        return {'display_name': name, 'amount': 100, 'unit': 'g', 'kcal': kcal}

    def test_missing_or_malformed_versions_never_mutate_the_ledger(self):
        meal = self.meal()
        for value in (None, 1, True, '', '1', '01:1', '1:01', '1:-1'):
            with self.assertRaises(ApiError) as failure:
                update_meal(meal['id'], {'version': value, 'items': [self.item('bad', 500)]})
            self.assertEqual(failure.exception.code, 'VALIDATION_ERROR')
            with self.assertRaises(ApiError):
                delete_meal(meal['id'], {'version': value})
            with self.assertRaises(ApiError):
                set_water_total(today(), {'version': value, 'total_ml': 900})
        self.assertEqual(get_meal(meal['id']), meal)
        self.assertEqual(get_water_day(today())['total_ml'], 0)

    def test_two_parallel_meal_edits_commit_exactly_one_complete_result(self):
        meal = self.meal()
        barrier = threading.Barrier(2)
        def write(name, kcal):
            barrier.wait(timeout=5)
            try:
                return update_meal(meal['id'], {'version': meal['version'], 'items': [self.item(name, kcal)]})
            except ApiError as error:
                return error
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda args: write(*args), [('phone', 250), ('desktop', 400)]))
        errors = [result for result in results if isinstance(result, ApiError)]
        winners = [result for result in results if isinstance(result, dict)]
        self.assertEqual(len(winners), 1)
        self.assertEqual((errors[0].code, errors[0].status), ('VERSION_CONFLICT', 409))
        current = get_meal(meal['id'])
        self.assertEqual(current['items'], winners[0]['items'])
        self.assertEqual(day_summary(today())['energy']['intake_kcal'], current['items'][0]['kcal'])
        with connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM outbox_events WHERE event_type='MealStatusChanged'").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM audit_logs WHERE action='meal.updated'").fetchone()[0], 1)

    def test_edit_field_types_and_fractional_water_are_rejected_before_writes(self):
        meal = self.meal()
        for fields in ({'status': []}, {'meal_type': {}}, {'note': ['bad']}):
            with self.assertRaises(ApiError) as invalid:
                update_meal(meal['id'], {'version': meal['version'], **fields})
            self.assertEqual(invalid.exception.code, 'VALIDATION_ERROR')
        water = get_water_day(today())
        for value in (1.5, True, '3.7'):
            with self.assertRaises(ApiError):
                add_water({'amount_ml': value})
            with self.assertRaises(ApiError):
                set_water_total(today(), {'version': water['version'], 'total_ml': value})
        self.assertEqual(get_meal(meal['id']), meal)
        self.assertEqual(get_water_day(today()), water)

    def test_stale_delete_and_edit_do_not_overwrite_each_other_and_undo_is_versioned(self):
        meal = self.meal()
        edited = update_meal(meal['id'], {'version': meal['version'], 'note': 'keep latest'})
        with self.assertRaises(ApiError) as stale:
            delete_meal(meal['id'], {'version': meal['version']})
        self.assertEqual(stale.exception.status, 409)
        removed = delete_meal(meal['id'], {'version': edited['version']})
        self.assertEqual(delete_meal(meal['id'], {'version': edited['version']}), removed)
        with self.assertRaises(ApiError) as deleted:
            update_meal(meal['id'], {'version': edited['version'], 'note': 'resurrect'})
        self.assertEqual(deleted.exception.status, 409)
        restored = restore_meal(meal['id'], {'version': removed['version']})
        self.assertEqual(restored['note'], 'keep latest')
        with self.assertRaises(ApiError):
            delete_meal(meal['id'], {'version': edited['version']})
        second = delete_meal(meal['id'], {'version': restored['version']})
        with self.assertRaises(ApiError) as old_undo:
            restore_meal(meal['id'], {'version': removed['version']})
        self.assertEqual(old_undo.exception.status, 409)
        self.assertNotEqual(second['version'], removed['version'])

    def test_water_correction_detects_intervening_additions_and_keeps_other_days_independent(self):
        day = today()
        original = get_water_day(day)
        add_water({'local_date': day, 'amount_ml': 300}, 'water-key')
        current = get_water_day(day)
        versions = export_data('diet')['tables']['water_day_versions']
        self.assertEqual(versions[0]['local_date'], day)
        with self.assertRaises(ApiError) as stale:
            set_water_total(day, {'version': original['version'], 'total_ml': 100})
        self.assertEqual((stale.exception.code, stale.exception.status), ('VERSION_CONFLICT', 409))
        self.assertEqual(get_water_day(day), current)
        add_water({'local_date': day, 'amount_ml': 300}, 'water-key')
        self.assertEqual(get_water_day(day), current)
        add_water({'local_date': '2020-01-01', 'amount_ml': 200})
        updated = set_water_total(day, {'version': current['version'], 'total_ml': 150})
        self.assertEqual(updated['total_ml'], 150)
        self.assertNotEqual(updated['version'], current['version'])
        self.assertEqual(day_summary(day)['water_version'], updated['version'])

    def test_parallel_absolute_water_corrections_cannot_silently_replace_one_another(self):
        day = today()
        initial = get_water_day(day)
        barrier = threading.Barrier(2)
        def write(amount):
            barrier.wait(timeout=5)
            try:
                return set_water_total(day, {'version': initial['version'], 'total_ml': amount})
            except ApiError as error:
                return error
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(write, [150, 300]))
        winners = [result for result in results if isinstance(result, dict)]
        self.assertEqual(len(winners), 1)
        self.assertEqual(get_water_day(day), winners[0])
        self.assertEqual([result.status for result in results if isinstance(result, ApiError)], [409])

    def test_erasure_invalidates_even_an_empty_day_version_without_reusing_it(self):
        day = today()
        for category in ('diet', 'all'):
            original = get_water_day(day)
            delete_data(category, f'DELETE_{category.upper()}')
            self.assertEqual(export_data('diet')['tables']['water_day_versions'], [])
            current = get_water_day(day)
            self.assertEqual(current['total_ml'], 0)
            self.assertNotEqual(current['version'], original['version'])
            with self.assertRaises(ApiError) as stale:
                set_water_total(day, {'version': original['version'], 'total_ml': 500})
            self.assertEqual(stale.exception.status, 409)
            self.assertEqual(get_water_day(day), current)

    def test_upgrade_preserves_existing_meals_and_water_then_enforces_versions(self):
        legacy = Path(self.temp.name) / 'legacy-migrations'
        legacy.mkdir()
        for migration in database.MIGRATIONS.glob('*.sql'):
            if migration.name < '023':
                shutil.copyfile(migration, legacy / migration.name)
        with patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'legacy.sqlite3')}):
            with patch.object(database, 'MIGRATIONS', legacy):
                migrate()
                # Populate the legacy schema directly below; do not run a newer catalogue seeder.
                with connect() as db:
                    db.execute("INSERT INTO meals(id,user_id,local_date,meal_type,status) VALUES ('legacy-meal','local-user',?,'lunch','CONSUMED')", (today(),))
                    db.execute("INSERT INTO meal_items(id,meal_id,display_name,amount,unit,kcal) VALUES ('legacy-item','legacy-meal','legacy',100,'g',123)")
                    db.execute("INSERT INTO water_logs(id,user_id,occurred_at,local_date,amount_ml) VALUES ('legacy-water','local-user',CURRENT_TIMESTAMP,?,500)", (today(),))
            migrate()
            meal = get_meal('legacy-meal')
            self.assertEqual(meal['items'][0]['kcal'], 123)
            self.assertEqual(get_water_day(today())['total_ml'], 500)
            self.assertNotEqual(update_meal('legacy-meal', {'version': meal['version'], 'note': 'upgraded'})['version'], meal['version'])
