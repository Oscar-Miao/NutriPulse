import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.application.profile import provenance, service
from app.application.profile.privacy import delete_data, export_data
from app.application.recommendation import service as recommendation
from app.infrastructure.db import database
from app.infrastructure.db.database import connect, migrate
from app.infrastructure.db.seed import seed
from app.shared.errors import ApiError
from tests.profile_fixture import confirm_nutrition_scope, save_preferences


class WeightedPreferenceTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'weights.sqlite3')})
        self.environment.start()
        migrate()
        seed()
        confirm_nutrition_scope('1998-01-01')
        service.update_profile({'version': service.get_profile()['profile']['version'], 'formula_sex': 'male', 'height_cm': 175})
        service.add_measurement({'version': service.get_profile()['measurements_version'], 'weight_kg': 70})
        preview = service.preview_goal({'goal_type': 'maintenance'})
        service.set_goal({'goal_type': 'maintenance', 'preview_fingerprint': preview['input_fingerprint']})
        # Four equal-nutrition candidates isolate the preference/scenario terms.
        with connect() as db:
            db.execute('DELETE FROM recipe_ingredients')
            db.execute('DELETE FROM recipes')
            for ident, cuisine, spice, scenario, flavor in (
                ('a', 'chinese_home', 'none', 'self_cook', '清淡'),
                ('b', 'western', 'hot', 'self_cook', '香辣'),
                ('c', 'chinese_home', 'medium', 'takeout', '清淡'),
                ('d', 'japanese', 'mild', 'dine_in', '咸鲜')):
                db.execute('''INSERT INTO recipes(id,name,cuisine_code,spice_level,scenario,estimated_cost_cny,
                    cook_minutes,flavors_json,preference_metadata_source) VALUES (?,?,?,?,?,10,10,?,'synthetic-tags')''',
                    (ident, ident, cuisine, spice, scenario, json.dumps([flavor])))
                db.executemany('INSERT INTO recipe_ingredients(recipe_id,food_id,amount,grams) VALUES (?,?,100,100)',
                               [(ident, 'rice'), (ident, 'tofu')])

    def tearDown(self):
        self.environment.stop()
        self.temp.cleanup()

    def body(self, **changes):
        return {'version': service.get_profile()['preferences_version'], 'allergies': [], 'allergy_severities': {},
            'restrictions': [], 'preferences': [], 'dining': {'max_cost_cny': 20, 'max_cook_minutes': 30,
                'flavors': [], 'flavor_weights': {}, 'preferred_scenario': 'any'}} | changes

    def save(self, preferences=None, **changes):
        return save_preferences(self.body(preferences=preferences or [], **changes))

    def recommend(self, **data):
        with patch('app.application.recommendation.service.configured', return_value=False):
            return recommendation.recommend({'meal_type': 'dinner'} | data)

    def by_id(self, result):
        return {row['candidate_ref_id']: row for row in result['items']}

    def test_catalogue_has_typed_preferences_and_preview_preserves_active_state(self):
        catalog = service.preferences_catalog()
        self.assertEqual(set(catalog['preference_categories']), {'like_food', 'dislike_food', 'cuisine', 'spice', 'scenario'})
        body = self.body(preferences=[{'category': 'cuisine', 'value_code': 'western', 'weight': .75}])
        before = service.get_profile()
        proposal = service.preview_preferences(body)
        self.assertEqual(proposal['values']['preferences'], body['preferences'])
        self.assertEqual(service.get_profile(), before)

    def test_unsupported_duplicates_and_invalid_weights_do_not_silently_change_preferences(self):
        before = service.get_profile()
        for rows in ([{'category': 'protein', 'value_code': 'tofu', 'weight': 1}],
                     [{'category': 'cuisine', 'value_code': 'unknown', 'weight': 1}],
                     [{'category': 'spice', 'value_code': 'none', 'weight': True}],
                     [{'category': 'spice', 'value_code': 'none', 'weight': '1'}],
                     [{'category': 'spice', 'value_code': 'none', 'weight': float('nan')}],
                     [{'category': 'like_food', 'value_code': 'tofu', 'weight': -1}],
                     [{'category': 'spice', 'value_code': 'none', 'weight': .5}] * 2):
            with self.subTest(rows=rows), self.assertRaises(ApiError):
                service.preview_preferences(self.body(preferences=rows))
        for weights in ({}, {'清淡': True}, {'清淡': 1.1}, {'清淡': float('inf')}, {'咸鲜': 1}, None):
            dining = self.body()['dining'] | {'flavors': ['清淡'], 'flavor_weights': weights}
            with self.subTest(weights=weights), self.assertRaises(ApiError):
                service.preview_preferences(self.body(dining=dining))
        self.assertEqual(service.get_profile(), before)

    def test_cuisine_and_spice_priorities_change_equal_candidate_scores(self):
        self.save([{'category': 'cuisine', 'value_code': 'western', 'weight': .75},
                   {'category': 'spice', 'value_code': 'hot', 'weight': .25}])
        result = self.recommend()
        rows = self.by_id(result)
        self.assertEqual(result['items'][0]['candidate_ref_id'], 'b')
        self.assertEqual(rows['b']['score_components']['preference'], 75)
        self.assertEqual(rows['a']['score_components']['preference'], 50)
        self.assertEqual([row['contribution'] for row in rows['b']['preference_evidence']], [18.75, 6.25])
        self.assertTrue(rows['b']['ranking_version'].startswith('recommend-v4-preferences-'))

    def test_negative_and_zero_priorities_are_soft_and_do_not_become_exclusions(self):
        self.save([{'category': 'cuisine', 'value_code': 'chinese_home', 'weight': -1},
                   {'category': 'spice', 'value_code': 'none', 'weight': 0}])
        rows = self.by_id(self.recommend())
        self.assertEqual(set(rows), {'a', 'b', 'c', 'd'})
        self.assertEqual(rows['a']['score_components']['preference'], 25)
        self.assertEqual(rows['b']['score_components']['preference'], 50)
        self.assertEqual(rows['a']['preference_evidence'][1]['contribution'], 0)

    def test_flavor_weights_contribute_their_declared_direction_and_strength(self):
        dining = self.body()['dining'] | {'flavors': ['清淡', '香辣'], 'flavor_weights': {'清淡': .25, '香辣': -.75}}
        self.save(dining=dining)
        rows = self.by_id(self.recommend())
        self.assertEqual(rows['a']['score_components']['preference'], 55)
        self.assertEqual(rows['b']['score_components']['preference'], 35)
        self.assertEqual(rows['b']['preference_evidence'][0]['matched'], False)
        self.assertEqual(rows['b']['preference_evidence'][1]['contribution'], -15)

    def test_multi_scenario_priority_is_applied_only_in_explicit_cross_scenario_mode(self):
        self.save([{'category': 'scenario', 'value_code': 'takeout', 'weight': 1},
                   {'category': 'scenario', 'value_code': 'self_cook', 'weight': -.5}])
        rows = self.by_id(self.recommend())
        self.assertEqual(rows['c']['score_components']['scenario'], 100)
        self.assertEqual(rows['a']['score_components']['scenario'], 25)
        self.assertEqual(rows['d']['score_components']['scenario'], 50)
        selected = self.by_id(self.recommend(scenario='self_cook'))
        self.assertEqual(set(selected), {'a', 'b'})
        self.assertTrue(all(row['score_components']['scenario'] == 100 for row in selected.values()))

    def test_weights_do_not_override_allergies_price_time_or_ingredient_restrictions(self):
        with connect() as db:
            db.execute("UPDATE recipe_ingredients SET food_id='yogurt' WHERE recipe_id='b' AND food_id='tofu'")
            db.execute("UPDATE recipes SET cook_minutes=80 WHERE id='a'")
            db.execute("UPDATE recipes SET estimated_cost_cny=100 WHERE id='c'")
        self.save([{'category': 'cuisine', 'value_code': 'western', 'weight': 1}],
                  allergies=['milk'], allergy_severities={'milk': 'mild'})
        rows = self.by_id(self.recommend())
        self.assertEqual(set(rows), {'d'})

    def test_missing_recipe_metadata_has_neutral_evidence_instead_of_guessed_matches(self):
        with connect() as db:
            db.execute("UPDATE recipes SET cuisine_code=NULL,spice_level=NULL,preference_metadata_source=NULL WHERE id='b'")
        self.save([{'category': 'cuisine', 'value_code': 'western', 'weight': 1},
                   {'category': 'spice', 'value_code': 'hot', 'weight': -1}])
        row = self.by_id(self.recommend())['b']
        self.assertEqual(row['score_components']['preference'], 50)
        self.assertTrue(all(part['matched'] is None and part['contribution'] == 0 for part in row['preference_evidence']))
        self.assertIsNone(row['recipe_features']['cuisine_label'])

    def test_agent_explanations_cannot_reverse_server_scoring(self):
        self.save([{'category': 'cuisine', 'value_code': 'western', 'weight': 1}])
        baseline = self.recommend()
        def explain(kind, payload, **kwargs):
            self.assertTrue(all('server_score' in row and 'preference_evidence' in row for row in payload['safe_candidates']))
            return {'recipe_ids': [row['id'] for row in reversed(payload['safe_candidates'])]}
        with patch('app.application.recommendation.service.configured', return_value=True), \
                patch('app.application.recommendation.service.invoke', side_effect=explain):
            actual = recommendation.recommend({'meal_type': 'dinner'})
        self.assertEqual([row['candidate_ref_id'] for row in actual['items']], [row['candidate_ref_id'] for row in baseline['items']])

    def test_recipe_and_preference_edits_do_not_rewrite_historical_matching_evidence(self):
        self.save([{'category': 'cuisine', 'value_code': 'western', 'weight': .5}])
        saved = self.recommend()
        original = self.by_id(saved)['b']
        self.save([{'category': 'cuisine', 'value_code': 'western', 'weight': -1}])
        with connect() as db:
            db.execute("UPDATE recipes SET cuisine_code='japanese',flavors_json='[]' WHERE id='b'")
        historical = self.by_id(recommendation.get_recommendations(saved['session']['id']))['b']
        self.assertEqual(historical['recipe_features'], original['recipe_features'])
        self.assertEqual(historical['preference_evidence'], original['preference_evidence'])
        self.assertEqual(historical['flavors'], ['香辣'])
        self.assertEqual(historical['score'], original['score'])

    def test_old_history_does_not_borrow_current_recipe_features(self):
        saved = self.recommend()
        with connect() as db:
            context = json.loads(saved['session']['context_snapshot_json'])
            del context['recipe_features']
            del context['preference_evidence']
            db.execute('UPDATE recommendation_sessions SET context_snapshot_json=? WHERE id=?', (json.dumps(context), saved['session']['id']))
        rows = recommendation.get_recommendations(saved['session']['id'])['items']
        self.assertTrue(all(row['recipe_features'] is None and row['preference_evidence'] is None and row['flavors'] is None for row in rows))

    def test_source_export_erasure_and_target_independence_include_flavor_weights(self):
        target = service.get_profile()['target']['id']
        dining = self.body()['dining'] | {'flavors': ['清淡'], 'flavor_weights': {'清淡': .625}}
        self.save([{'category': 'spice', 'value_code': 'none', 'weight': .375}], dining=dining)
        row = next(row for row in provenance.current()['items'] if row['field'] == 'dining.flavor_weights')
        self.assertEqual(row['metadata']['source'], 'manual')
        self.assertEqual(row['value'], {'清淡': .625})
        self.assertEqual(service.get_profile()['target']['id'], target)
        exported = export_data('profile')['tables']
        self.assertEqual(exported['dining_preferences'][0]['flavor_weights'], {'清淡': .625})
        delete_data('profile', 'DELETE_PROFILE')
        self.assertEqual(service.get_profile()['dining']['flavor_weights'], {})

    def test_upgrade_preserves_old_equal_flavors_and_custom_recipe_metadata_is_not_invented(self):
        old = Path(self.temp.name) / 'old'
        old.mkdir()
        for migration in database.MIGRATIONS.glob('*.sql'):
            if migration.name < '033':
                shutil.copyfile(migration, old / migration.name)
        with patch.dict(os.environ, {'NUTRIPULSE_DB': str(Path(self.temp.name) / 'old.sqlite3')}):
            with patch.object(database, 'MIGRATIONS', old):
                migrate()
                with connect() as db:
                    db.execute('''INSERT INTO dining_preferences(user_id,max_cost_cny,max_cook_minutes,flavor_codes_json,preferred_scenario)
                        VALUES ('local-user',25,40,'["清淡","咸鲜"]','takeout')''')
                    db.execute("INSERT INTO recipes(id,name) VALUES ('r1','自定义同ID菜谱')")
            migrate()
            seed()
            dining = service.get_profile()['dining']
            self.assertEqual(dining['flavor_weights'], {'清淡': 1, '咸鲜': 1})
            self.assertEqual((dining['max_cost_cny'], dining['max_cook_minutes'], dining['preferred_scenario']), (25, 40, 'takeout'))
            with connect() as db:
                self.assertIsNone(db.execute("SELECT cuisine_code FROM recipes WHERE id='r1'").fetchone()[0])
                self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_stale_weight_preview_cannot_overwrite_a_newer_priority(self):
        body = self.body(preferences=[{'category': 'cuisine', 'value_code': 'western', 'weight': .25}])
        preview = service.preview_preferences(body)
        self.save([{'category': 'cuisine', 'value_code': 'western', 'weight': .75}])
        with self.assertRaises(ApiError) as stale:
            service.set_preferences(body | {'preview_fingerprint': preview['input_fingerprint']})
        self.assertEqual(stale.exception.status, 409)
        self.assertEqual(service.get_profile()['preferences'][0]['weight'], .75)
