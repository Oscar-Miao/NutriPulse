import json
import os
import shutil
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from app.application.profile import provenance, service
from app.application.profile.privacy import delete_data, export_data
from app.application.recommendation import chat, service as recommendations
from app.infrastructure.db import database
from app.infrastructure.db.database import connect, migrate
from app.infrastructure.db.seed import seed
from app.shared.errors import ApiError
from tests.profile_fixture import confirm_nutrition_scope, save_preferences


class DietaryProfileTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'dietary.sqlite3')})
        self.environment.start()
        migrate()
        seed()
        confirm_nutrition_scope('1998-01-01')
        service.update_profile({'version': service.get_profile()['profile']['version'], 'formula_sex': 'male', 'height_cm': 175})
        service.add_measurement({'version': service.get_profile()['measurements_version'], 'weight_kg': 70})
        proposal = service.preview_goal({'goal_type': 'maintenance'})
        service.set_goal({'goal_type': 'maintenance', 'preview_fingerprint': proposal['input_fingerprint']})

    def tearDown(self):
        self.environment.stop()
        self.temp.cleanup()

    def body(self, **changes):
        return {'version': service.get_profile()['preferences_version'], 'allergies': [],
                'allergy_severities': {}, 'restrictions': [], 'preferences': []} | changes

    def test_alias_preview_is_read_only_and_binds_exact_raw_mapping_and_grades(self):
        before = service.get_profile()
        body = self.body(allergies=['花生', 'milk', '牛奶'], allergy_severities={'peanut': 'severe', 'milk': 'unknown'},
                         restrictions=['米饭', '不吃牛肉'])
        preview = service.preview_preferences(body)
        self.assertEqual(preview['values']['allergies'], ['milk', 'peanut'])
        self.assertEqual(preview['values']['restrictions'], ['no_beef', 'rice'])
        self.assertEqual([row['raw'] for row in preview['mappings']], ['花生', 'milk', '牛奶', '米饭', '不吃牛肉'])
        self.assertEqual(service.get_profile(), before)
        for change in ({'allergies': ['peanut', 'milk']}, {'allergy_severities': {'peanut': 'mild', 'milk': 'unknown'}},
                       {'restrictions': ['rice']}):
            with self.subTest(change=change), self.assertRaises(ApiError) as conflict:
                service.set_preferences(body | change | {'preview_fingerprint': preview['input_fingerprint']})
            self.assertEqual(conflict.exception.status, 409)
        saved = service.set_preferences(body | {'preview_fingerprint': preview['input_fingerprint']})
        self.assertEqual(saved['allergy_severities'], {'peanut': 'severe', 'milk': 'unknown'})
        self.assertEqual(saved['dietary_review_issues'], [])

    def test_grade_unknown_is_explicit_and_omitting_grade_updates_preserves_old_information_and_notes(self):
        saved = save_preferences(self.body(allergies=['milk'], allergy_severities={'milk': 'severe'}))
        with connect() as db:
            db.execute("UPDATE user_allergies SET notes='原备注' WHERE allergen_code='milk'")
        body = {'version': saved['preferences_version'], 'allergies': ['milk', 'egg'], 'restrictions': [], 'preferences': []}
        saved = save_preferences(body)
        self.assertEqual(saved['allergy_severities'], {'milk': 'severe', 'egg': 'unknown'})
        with connect() as db:
            self.assertEqual(db.execute("SELECT notes FROM user_allergies WHERE allergen_code='milk'").fetchone()[0], '原备注')

    def test_a_catalogue_label_change_cannot_reuse_an_old_mapping_confirmation(self):
        body = self.body(restrictions=['rice'])
        preview = service.preview_preferences(body)
        with connect() as db:
            db.execute("UPDATE food_items SET name='改名的米饭' WHERE id='rice'")
        with self.assertRaises(ApiError) as changed:
            service.set_preferences(body | {'preview_fingerprint': preview['input_fingerprint']})
        self.assertEqual(changed.exception.status, 409)
        self.assertEqual(service.get_profile()['restrictions'], [])

    def test_ambiguous_free_text_requires_an_explicit_food_code(self):
        with connect() as db:
            db.executemany('INSERT INTO food_aliases(id,food_id,alias) VALUES (?,?,?)',
                [('alias-one', 'rice', '同名食材'), ('alias-two', 'tofu', '同名食材')])
        with self.assertRaises(ApiError):
            service.preview_preferences(self.body(restrictions=['同名食材']))
        self.assertEqual(service.preview_preferences(self.body(restrictions=['tofu']))['values']['restrictions'], ['tofu'])

    def test_boundary_rejects_unknowns_partial_grade_maps_and_unconfirmed_mutations(self):
        original = service.get_profile()
        for changes in ({'allergies': ['麸质']}, {'restrictions': ['不知道的忌口']},
                        {'allergy_severities': None}, {'allergy_severities': {'milk': 'severe'}},
                        {'allergies': ['milk'], 'allergy_severities': {}},
                        {'allergies': ['milk'], 'allergy_severities': {'milk': 'medical_certified'}},
                        {'allergies': ['milk'], 'allergy_severities': {'milk': True}},
                        {'restrictions': [True]}, {'unexpected': 1}):
            with self.subTest(changes=changes), self.assertRaises(ApiError):
                service.preview_preferences(self.body(**changes))
        with self.assertRaises(ApiError):
            service.set_preferences(self.body())
        self.assertEqual(service.get_profile(), original)

    def test_every_grade_filters_allergens_and_newest_grade_is_in_local_recommendation_evidence(self):
        for grade in ('unknown', 'mild', 'moderate', 'severe'):
            state = save_preferences(self.body(allergies=['milk'], allergy_severities={'milk': grade}))
            with patch('app.application.recommendation.service.configured', return_value=False):
                result = recommendations.recommend({'meal_type': 'dinner'})
            for row in result['items']:
                self.assertNotIn('yogurt', {item['food_id'] for item in recommendations.recipe_detail(row['candidate_ref_id'])['ingredients']})
            with connect() as db:
                context = json.loads(db.execute('SELECT context_snapshot_json FROM recommendation_sessions ORDER BY rowid DESC LIMIT 1').fetchone()[0])
                self.assertEqual(context['allergy_severities'], {'milk': grade})
            self.assertEqual(state['allergy_severities'], {'milk': grade})

    def test_patterns_apply_to_recipe_chat_substitution_and_unknown_food_classification(self):
        with connect() as db:
            db.execute("INSERT INTO recipes(id,name,estimated_cost_cny) VALUES ('vegan-test','合成米饭豆腐餐',10)")
            db.executemany("INSERT INTO recipe_ingredients(recipe_id,food_id,amount,grams) VALUES ('vegan-test',?,100,100)", [('rice',), ('tofu',)])
        state = save_preferences(self.body(restrictions=['纯素', '不吃牛肉']))
        self.assertEqual(state['restrictions'], ['no_beef', 'vegan'])
        with patch('app.application.recommendation.service.configured', return_value=False):
            result = recommendations.recommend({'meal_type': 'dinner'})
        self.assertIn('vegan-test', {item['candidate_ref_id'] for item in result['items']})
        for item in result['items']:
            detail = recommendations.recipe_detail(item['candidate_ref_id'])
            self.assertTrue({part['food_id'] for part in detail['ingredients']} <= {'oats', 'rice', 'broccoli', 'tofu', 'banana', 'sweet_potato', 'peanut'})
            for substitution in detail['substitutions']:
                self.assertNotIn(substitution['replacement_food_id'], {'beef', 'chicken', 'egg', 'salmon', 'yogurt'})
        budget = {'has_target': False}
        for ident, name in (('beef', '瘦牛肉'), ('yogurt', '无糖酸奶')):
            with self.assertRaises(ApiError) as violation:
                chat._check_proposal({'meal_type': 'dinner', 'items': [{'food_id': ident, 'name': name, 'grams': 100, 'kcal': 100}]}, state, budget)
            self.assertEqual(violation.exception.code, 'HARD_CONSTRAINT_VIOLATION')
        self.assertTrue(recommendations._violates_ingredients([{'food_id': 'new-food', 'name': '未知分类', 'verified': 1, 'allergens_json': '[]'}], {'vegan'}))

    def test_missing_certification_never_appears_as_a_compliant_recipe_or_chat_proposal(self):
        for tag in ('halal', 'kosher', 'gluten_free'):
            body = self.body(restrictions=[tag])
            proposal = service.preview_preferences(body)
            self.assertTrue(any('证据' in warning for warning in proposal['warnings']))
            state = service.set_preferences(body | {'preview_fingerprint': proposal['input_fingerprint']})
            with patch('app.application.recommendation.service.configured', return_value=False):
                self.assertEqual(recommendations.recommend({'meal_type': 'dinner'})['items'], [])
            with self.assertRaises(ApiError):
                chat._check_proposal({'meal_type': 'dinner', 'items': [{'food_id': 'rice', 'name': '米饭', 'grams': 100, 'kcal': 116}]}, state, {'has_target': False})

    def test_acceptance_rechecks_new_restrictions_instead_of_an_old_candidate_snapshot(self):
        with patch('app.application.recommendation.service.configured', return_value=False):
            old = recommendations.recommend({'meal_type': 'dinner'})
        item = old['items'][0]
        food = recommendations.recipe_detail(item['candidate_ref_id'])['ingredients'][0]['food_id']
        save_preferences(self.body(restrictions=[food]))
        with self.assertRaises(ApiError) as blocked:
            recommendations.accept(item['id'])
        self.assertEqual(blocked.exception.status, 409)
        with connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM meals').fetchone()[0], 0)

    def test_unknown_legacy_constraint_requires_explicit_mapping_before_generation(self):
        with connect() as db:
            db.execute("INSERT INTO user_dietary_restrictions(id,user_id,restriction_code) VALUES ('old','local-user','旧未知限制')")
        state = service.get_profile()
        self.assertEqual(state['dietary_review_issues'], ['旧未知限制'])
        with self.assertRaises(ApiError) as failure:
            recommendations.recommend({'meal_type': 'dinner'})
        self.assertEqual(failure.exception.code, 'DIETARY_REVIEW_REQUIRED')
        with self.assertRaises(ApiError):
            chat._safe_recipes(state, {'has_target': False})

    def test_parallel_confirmation_and_privacy_erasure_reject_old_previews(self):
        body = self.body(allergies=['peanut'], allergy_severities={'peanut': 'severe'})
        preview = service.preview_preferences(body)
        request = body | {'preview_fingerprint': preview['input_fingerprint']}
        def save(_):
            try:
                return service.set_preferences(request)
            except ApiError as error:
                return error.status
        with ThreadPoolExecutor(max_workers=2) as pool:
            result = list(pool.map(save, range(2)))
        self.assertEqual(result.count(409), 1)
        delete_data('profile', 'DELETE_PROFILE')
        with self.assertRaises(ApiError) as erased:
            service.set_preferences(request)
        self.assertEqual(erased.exception.status, 409)
        self.assertEqual(service.get_profile()['allergy_severities'], {})

    def test_grade_provenance_resets_review_and_export_erasure_are_complete(self):
        save_preferences(self.body(allergies=['milk'], allergy_severities={'milk': 'mild'}))
        fields = provenance.current()
        row = next(row for row in fields['items'] if row['field'] == 'diet.allergy_severities')
        self.assertEqual(row['value'], {'milk': 'mild'})
        self.assertEqual(row['metadata']['source'], 'manual')
        provenance.review({'version': fields['version'], 'field': row['field'], 'field_version': row['metadata']['version'], 'action': 'review'})
        save_preferences(self.body(allergies=['milk'], allergy_severities={'milk': 'severe'}))
        current = next(row for row in provenance.current()['items'] if row['field'] == 'diet.allergy_severities')
        self.assertEqual(current['metadata']['verification'], 'unverified')
        exported = export_data('profile')['tables']
        self.assertEqual(exported['user_allergies'][0]['severity'], 'severe')
        self.assertTrue(any(row['field_key'] == 'diet.allergy_severities' for row in exported['profile_field_events']))
        delete_data('profile', 'DELETE_PROFILE')
        self.assertEqual(export_data('profile')['tables']['user_allergies'], [])

    def test_failed_source_write_rolls_back_all_lists_grade_and_versions(self):
        before = service.get_profile()
        body = self.body(allergies=['milk'], allergy_severities={'milk': 'severe'})
        preview = service.preview_preferences(body)
        with patch('app.application.profile.provenance.record_changes', side_effect=RuntimeError('disk failure')):
            with self.assertRaises(RuntimeError):
                service.set_preferences(body | {'preview_fingerprint': preview['input_fingerprint']})
        self.assertEqual(service.get_profile(), before)

    def test_upgrade_preserves_explicit_grade_and_marks_old_avoid_as_unknown(self):
        old = Path(self.temp.name) / 'migrations'
        old.mkdir()
        for migration in database.MIGRATIONS.glob('*.sql'):
            if migration.name < '032':
                shutil.copyfile(migration, old / migration.name)
        with patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'legacy.sqlite3')}):
            with patch.object(database, 'MIGRATIONS', old):
                migrate()
                # Populate the legacy schema directly below; do not run a newer catalogue seeder.
                with connect() as db:
                    db.execute("INSERT INTO user_allergies(id,user_id,allergen_code,notes) VALUES ('old','local-user','milk','保留')")
                    db.execute("INSERT INTO user_allergies(id,user_id,allergen_code,severity) VALUES ('graded','local-user','peanut','severe')")
            migrate()
            self.assertEqual(service.get_profile()['allergy_severities'], {'milk': 'unknown', 'peanut': 'severe'})
            with connect() as db:
                self.assertEqual(db.execute("SELECT notes FROM user_allergies WHERE id='old'").fetchone()[0], '保留')
                db.execute("INSERT INTO user_allergies(id,user_id,allergen_code) VALUES ('new','local-user','egg')")
                self.assertEqual(db.execute("SELECT severity FROM user_allergies WHERE id='new'").fetchone()[0], 'unknown')
                self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])
