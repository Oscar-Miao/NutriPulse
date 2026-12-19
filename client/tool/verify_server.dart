// Run only against a disposable QA server, never the personal database.
import 'dart:io';
import 'dart:convert';
import 'package:nutripulse/core/api.dart';
import 'package:nutripulse/core/data.dart';
import 'package:nutripulse/features/fitness/prescription.dart';

void check(bool condition, String description) {
  if (!condition) throw StateError(description);
  stdout.writeln('PASS $description');
}

Future<void> main(List<String> args) async {
  if (args.length != 1) {
    throw ArgumentError(
      'Usage: dart run tool/verify_server.dart http://127.0.0.1:8791 (isolated QA database only)',
    );
  }
  final api = ApiClient(baseUrl: args.single);
  final day = today();
  try {
    final initialProfile = await api.get('/profile');
    final initialSavedProfile = await api.put('/profile', {
      'version': initialProfile.obj('profile')['version'],
      'display_name': 'Flutter QA',
      'birth_date': '1996-03-15',
      'formula_sex': 'male',
      'height_cm': 175,
      'activity_level': 'moderate',
      'occupation_activity': 'seated',
      'average_steps_per_day': 6500,
    });
    check(
      initialSavedProfile.obj('profile')['occupation_activity'] == 'seated' &&
          initialSavedProfile.obj('profile')['average_steps_per_day'] == 6500 &&
          initialSavedProfile.obj('profile')['activity_profile_source'] ==
              'user_reported' &&
          initialSavedProfile.obj('profile')['activity_profile_updated_at']
              is String &&
          initialSavedProfile.obj('profile')['activity_profile_version'] !=
              initialProfile.obj('profile')['activity_profile_version'],
      'self reported activity context has its own source, update time and version',
    );
    try {
      await api.put('/profile', {
        'version': initialProfile.obj('profile')['version'],
        'display_name': 'stale name',
      });
      throw StateError('A stale profile edit must fail');
    } on ApiException catch (error) {
      check(
        error.status == 409 && error.code == 'VERSION_CONFLICT',
        'stale profile edits cannot replace current body data',
      );
    }
    final avatarEmpty = await api.get('/profile/avatar');
    final avatarBefore = await api.get('/profile');
    check(
      avatarEmpty['has_image'] == false &&
          !avatarBefore.obj('avatar').containsKey('image_base64'),
      'avatar starts unset and ordinary profile responses exclude portrait bytes',
    );
    final avatarOriginalBody = <String, dynamic>{
      'version': avatarEmpty['version'],
      'image_base64': base64Encode(
        await File('test/fixtures/avatar.jpg').readAsBytes(),
      ),
      'mime_type': 'image/jpeg',
    };
    final avatarOriginalKey = operationKey();
    final avatarSaved = await api.post(
      '/profile/avatar',
      avatarOriginalBody,
      avatarOriginalKey,
    );
    final avatarRetry = await api.post(
      '/profile/avatar',
      avatarOriginalBody,
      avatarOriginalKey,
    );
    check(
      avatarSaved.obj('current')['has_image'] == true &&
          avatarRetry.obj('current')['version'] ==
              avatarSaved.obj('current')['version'],
      'avatar upload retries keep one current image and one revision',
    );
    final avatarHub = (await api.get(
      '/profile?include_avatar=true',
    )).obj('avatar');
    check(
      avatarHub['version'] == avatarSaved.obj('current')['version'] &&
          avatarHub['image_base64'] ==
              avatarSaved.obj('current')['image_base64'] &&
          avatarHub.n('width') <= 512,
      'profile hub reads portrait bytes and metadata from the same snapshot',
    );
    final avatarRemoved = await api.post('/profile/avatar', {
      'version': avatarSaved.obj('current')['version'],
      'image_base64': null,
    }, operationKey());
    final avatarOldRetry = await api.post(
      '/profile/avatar',
      avatarOriginalBody,
      avatarOriginalKey,
    );
    check(
      avatarRemoved.obj('current')['has_image'] == false &&
          avatarOldRetry['superseded'] == true &&
          avatarOldRetry.obj('current')['image_base64'] == null,
      'retrying an old avatar upload cannot resurrect a later removed image',
    );
    try {
      await api.post('/profile/avatar', avatarOriginalBody, operationKey());
      throw StateError('Stale avatar edits must fail');
    } on ApiException catch (error) {
      check(
        error.status == 409 && error.code == 'VERSION_CONFLICT',
        'avatar versions reject stale replacements',
      );
    }
    check(
      (await api.get('/profile')).obj('profile')['version'] ==
          avatarBefore.obj('profile')['version'],
      'avatar changes leave the body profile version unchanged',
    );
    final beforeHeightReview = await api.get('/profile');
    check(
      beforeHeightReview.obj('height_review_rule')['difference_cm'] == 5,
      'profile publishes an explicit height entry-review rule',
    );
    final heightBody = <String, dynamic>{
      'version': beforeHeightReview.obj('profile')['version'],
      'height_cm': 180.25,
    };
    try {
      await api.put('/profile', heightBody);
      throw StateError('A large height change must require acknowledgment');
    } on ApiException catch (error) {
      check(
        error.status == 409 && error.code == 'MEASUREMENT_REVIEW_REQUIRED',
        'height changes require explicit acknowledgment before saving',
      );
    }
    final heightUpdated = await api.put('/profile', {
      ...heightBody,
      'height_reviewed': true,
    });
    check(
      heightUpdated.obj('profile')['height_cm'] == 180.25 &&
          !heightUpdated.obj('profile').containsKey('height_reviewed'),
      'confirmed height keeps its precision without becoming a stored verification flag',
    );
    await api.put('/profile', {
      'version': heightUpdated.obj('profile')['version'],
      'height_cm': 175,
      'height_reviewed': true,
    });
    await api.post('/measurements', {
      'version': initialProfile['measurements_version'],
      'weight_kg': 70,
      'body_fat_pct': 20,
    });
    final unconfirmed = await api.post('/goals/preview', {
      'goal_type': 'maintenance',
    });
    check(
      unconfirmed['ready'] == false && unconfirmed['proposed_target'] == null,
      'an unconfirmed applicability statement cannot produce an automatic target',
    );
    final scope = (await api.get('/profile')).obj('metabolism');
    final scopeBody = <String, dynamic>{
      for (final key in [
        'version',
        'bmr_method',
        'manual_bmr_kcal',
        'activity_factor_override',
        'locked_fields',
      ])
        key: scope[key],
      'target_eligibility': 'eligible',
    };
    final scopePreview = await api.post('/metabolism/preview', scopeBody);
    await api.put('/metabolism', {
      ...scopeBody,
      'preview_fingerprint': scopePreview['input_fingerprint'],
    });
    final preview = await api.post('/goals/preview', {
      'goal_type': 'maintenance',
    });
    check(
      preview['ready'] == true &&
          preview.obj('proposed_target').n('target_kcal') > 0,
      'goal preview uses the existing server calculation',
    );
    await api.post('/goals', {
      'goal_type': 'maintenance',
      'preview_fingerprint': preview['input_fingerprint'],
    });
    try {
      await api.post('/goals', {'goal_type': 'recovery'});
      throw StateError('A goal must be previewed first');
    } on ApiException catch (error) {
      check(
        error.status == 400,
        'goal activation requires a confirmed preview',
      );
    }
    try {
      await api.post('/goals', {
        'goal_type': 'maintenance',
        'preview_fingerprint': preview['input_fingerprint'],
      });
      throw StateError('An old preview must not replace the current goal');
    } on ApiException catch (error) {
      check(
        error.status == 409 && error.code == 'VERSION_CONFLICT',
        'a consumed goal preview cannot create another goal',
      );
    }
    final fieldState = await api.get('/profile/fields');
    final heightField = fieldState
        .rows('items')
        .singleWhere((row) => row['field'] == 'profile.height_cm');
    final heightMetadata = heightField.obj('metadata');
    final targetBeforeReview = (await api.get('/profile')).obj('target');
    check(
      heightField['value'] == 175 &&
          heightMetadata['source'] == 'manual' &&
          heightMetadata['effective_at'] is String &&
          heightMetadata['updated_at'] is String &&
          RegExp(r'^[0-9a-f]{64}$').hasMatch(heightMetadata.s('version')),
      'field provenance exposes the actual manual input, timestamps and stable version',
    );
    final oldEvidence = fieldState
        .obj('calculation')
        .rows('fields')
        .singleWhere((row) => row['field'] == 'height_cm');
    final plannedBeforeReview = await api.post('/goals/preview', {
      'goal_type': 'maintenance',
    });
    final reviewBody = <String, dynamic>{
      'version': fieldState['version'],
      'field': 'profile.height_cm',
      'field_version': heightMetadata['version'],
      'action': 'review',
    };
    final reviewedFields = await api.post('/profile/fields/review', reviewBody);
    final reviewedHeight = reviewedFields
        .rows('items')
        .singleWhere((row) => row['field'] == 'profile.height_cm');
    check(
      reviewedHeight.obj('metadata')['verification'] == 'user_reviewed' &&
          reviewedHeight['value'] == 175 &&
          reviewedHeight.obj('metadata')['version'] !=
              heightMetadata['version'] &&
          (await api.get('/profile')).obj('target')['id'] ==
              targetBeforeReview['id'],
      'review changes only annotations and leaves the current target unchanged',
    );
    final preservedEvidence = reviewedFields
        .obj('calculation')
        .rows('fields')
        .singleWhere((row) => row['field'] == 'height_cm');
    check(
      preservedEvidence.obj('metadata')['version'] ==
              oldEvidence.obj('metadata')['version'] &&
          preservedEvidence.obj('metadata')['verification'] == 'unverified' &&
          !targetBeforeReview.obj('inputs').containsKey('field_provenance'),
      'calculation evidence remains frozen and full provenance stays out of the public model profile',
    );
    try {
      await api.post('/profile/fields/review', reviewBody);
      throw StateError('A duplicate field review must conflict');
    } on ApiException catch (error) {
      check(
        error.status == 409,
        'an old field version cannot overwrite a newer review',
      );
    }
    try {
      await api.post('/goals', {
        'goal_type': 'maintenance',
        'preview_fingerprint': plannedBeforeReview['input_fingerprint'],
      });
      throw StateError(
        'Changed provenance must invalidate an unconfirmed goal',
      );
    } on ApiException catch (error) {
      check(
        error.status == 409,
        'a field review invalidates unconfirmed calculation context',
      );
    }
    final fieldHistory = await api.get(
      '/profile/fields/history?field=profile.height_cm&limit=1&offset=0',
    );
    check(
      fieldHistory.rows('items').single['event_type'] == 'review' &&
          fieldHistory['total'] >= 2 &&
          fieldHistory['version'] is String,
      'field history is paginated and versioned for consistent review',
    );
    final beforeGoalDetails = await api.get('/profile');
    final deadline = dayString(userToday().add(const Duration(days: 90)));
    final detailedGoal = <String, dynamic>{
      'goal_type': 'fat_loss',
      'target_weight_kg': 66.75,
      'target_date': deadline,
      'calorie_adjustment_override': -321.25,
    };
    final goalDetailsPreview = await api.post('/goals/preview', detailedGoal);
    check(
      goalDetailsPreview.obj('inputs')['calorie_adjustment_kcal'] == -321.25 &&
          goalDetailsPreview['target_date'] == deadline &&
          (await api.get('/profile')).obj('target')['id'] ==
              beforeGoalDetails.obj('target')['id'],
      'goal detail preview binds the deadline and precise calorie adjustment without writing',
    );
    try {
      await api.post('/goals', {
        ...detailedGoal,
        'target_date': null,
        'preview_fingerprint': goalDetailsPreview['input_fingerprint'],
      });
      throw StateError(
        'Changing a reviewed deadline must invalidate confirmation',
      );
    } on ApiException catch (error) {
      check(
        error.status == 409 && error.code == 'VERSION_CONFLICT',
        'a changed goal deadline cannot reuse an earlier confirmation',
      );
    }
    final savedDetails = await api.post('/goals', {
      ...detailedGoal,
      'preview_fingerprint': goalDetailsPreview['input_fingerprint'],
    });
    check(
      savedDetails.obj('goal')['target_date'] == deadline &&
          savedDetails.obj('goal')['target_weight_kg'] == 66.75 &&
          savedDetails.obj('target').obj('inputs')['calorie_adjustment_kcal'] ==
              -321.25,
      'confirmed goal details are stored in the goal and immutable target input snapshot',
    );
    final recalculatedDetails = await api.put('/profile', {
      'version': savedDetails.obj('profile')['version'],
      'height_cm': 176,
      'occupation_activity': 'walking',
      'average_steps_per_day': 9000,
    });
    final changedHeight = (await api.get(
      '/profile/fields',
    )).rows('items').singleWhere((row) => row['field'] == 'profile.height_cm');
    check(
      changedHeight['value'] == 176 &&
          changedHeight.obj('metadata')['verification'] == 'unverified' &&
          changedHeight.obj('metadata')['source'] == 'manual',
      'editing a reviewed value resets its annotation and records the new source',
    );
    check(
      recalculatedDetails.obj('target').obj('inputs')['goal_target_date'] ==
              deadline &&
          recalculatedDetails
                  .obj('target')
                  .obj('inputs')['calorie_adjustment_kcal'] ==
              -321.25,
      'automatic recalculation preserves the confirmed goal deadline and custom adjustment',
    );
    check(
      recalculatedDetails.obj('target').obj('inputs')['occupation_activity'] ==
              'walking' &&
          recalculatedDetails
                  .obj('target')
                  .obj('inputs')['average_steps_per_day'] ==
              9000 &&
          recalculatedDetails
                  .obj('target')
                  .obj('inputs')['activity_profile_version'] ==
              recalculatedDetails.obj('profile')['activity_profile_version'],
      'new target inputs capture the current self reported activity context and its version',
    );
    final contextExport = await api.get('/privacy/export?category=profile');
    final oldContextTarget = contextExport
        .obj('tables')
        .rows('nutrition_targets')
        .singleWhere((row) => row['id'] == savedDetails.obj('target')['id']);
    check(
      oldContextTarget.obj('input_snapshot')['average_steps_per_day'] == 6500,
      'changing activity context does not rewrite the previously confirmed target snapshot',
    );
    final clearedGoal = <String, dynamic>{
      'goal_type': 'fat_loss',
      'target_weight_kg': null,
      'target_date': null,
      'calorie_adjustment_override': null,
    };
    final clearGoalPreview = await api.post('/goals/preview', clearedGoal);
    final clearedDetails = await api.post('/goals', {
      ...clearedGoal,
      'preview_fingerprint': clearGoalPreview['input_fingerprint'],
    });
    check(
      clearedDetails.obj('goal')['target_date'] == null &&
          clearedDetails.obj('goal')['calorie_adjustment_override'] == null &&
          clearedDetails
                  .obj('target')
                  .obj('inputs')['calorie_adjustment_kcal'] ==
              -400 &&
          clearedDetails
                  .obj('target')
                  .obj('inputs')['custom_calorie_adjustment'] ==
              false,
      'explicitly clearing goal details restores the stage default rather than a manual zero',
    );
    final maintenancePreview = await api.post('/goals/preview', {
      'goal_type': 'maintenance',
    });
    final maintenanceState = await api.post('/goals', {
      'goal_type': 'maintenance',
      'preview_fingerprint': maintenancePreview['input_fingerprint'],
    });
    final contextGoal = await api.post('/goals/preview', {
      'goal_type': 'muscle_gain',
    });
    final changedContext = await api.put('/profile', {
      'version': maintenanceState.obj('profile')['version'],
      'occupation_activity': 'physical',
      'average_steps_per_day': 20000,
    });
    try {
      await api.post('/goals', {
        'goal_type': 'muscle_gain',
        'preview_fingerprint': contextGoal['input_fingerprint'],
      });
      throw StateError(
        'An activity context change must invalidate a reviewed goal',
      );
    } on ApiException catch (error) {
      check(
        error.status == 409 && error.code == 'VERSION_CONFLICT',
        'a goal preview expires when activity context changes even without a different TDEE',
      );
    }
    check(
      changedContext.obj('profile')['activity_level'] ==
              maintenanceState.obj('profile')['activity_level'] &&
          changedContext.obj('target')['tdee_kcal'] ==
              maintenanceState.obj('target')['tdee_kcal'],
      'occupation and self reported steps do not silently change the activity factor or add calorie credit',
    );
    final zeroContext = await api.put('/profile', {
      'version': changedContext.obj('profile')['version'],
      'average_steps_per_day': 0,
    });
    check(
      zeroContext.obj('profile')['average_steps_per_day'] == 0,
      'an explicitly reported zero step baseline is preserved',
    );
    final unknownContext = await api.put('/profile', {
      'version': zeroContext.obj('profile')['version'],
      'occupation_activity': null,
      'average_steps_per_day': null,
    });
    check(
      unknownContext.obj('profile')['occupation_activity'] == null &&
          unknownContext.obj('profile')['average_steps_per_day'] == null,
      'explicitly clearing activity context restores unknown values rather than zero',
    );
    final catalogue = await api.get('/preferences/catalog');
    check(
      catalogue.obj('severities').containsKey('severe') &&
          catalogue.obj('restrictions').containsKey('gluten_free'),
      'dietary catalogue separates user reported grades and independently verified requirements',
    );
    final originalDietProfile = await api.get('/profile');
    final dietaryBody = <String, dynamic>{
      'version': originalDietProfile['preferences_version'],
      'allergies': ['牛奶'],
      'allergy_severities': {'milk': 'severe'},
      'restrictions': ['米饭', '不吃牛肉'],
      'preferences': [],
    };
    final dietaryPreview = await api.post('/preferences/preview', dietaryBody);
    check(
      dietaryPreview.obj('values')['allergies'].single == 'milk' &&
          (dietaryPreview.obj('values')['restrictions'] as List).contains(
            'rice',
          ) &&
          (await api.get('/profile'))['preferences_version'] ==
              originalDietProfile['preferences_version'],
      'dietary preview maps names to standard tags without changing active restrictions',
    );
    try {
      await api.put('/preferences', {
        ...dietaryBody,
        'allergy_severities': {'milk': 'mild'},
        'preview_fingerprint': dietaryPreview['input_fingerprint'],
      });
      throw StateError('An altered grade must require another confirmation');
    } on ApiException catch (error) {
      check(
        error.status == 409,
        'a changed allergy grade cannot reuse a mapping confirmation',
      );
    }
    final gradedProfile = await api.put('/preferences', {
      ...dietaryBody,
      'preview_fingerprint': dietaryPreview['input_fingerprint'],
    });
    check(
      gradedProfile.obj('allergy_severities')['milk'] == 'severe' &&
          gradedProfile['dietary_review_issues'].isEmpty,
      'confirmed allergy grades and standard restrictions are saved with the current preference version',
    );
    final gradeField = (await api.get('/profile/fields'))
        .rows('items')
        .singleWhere((row) => row['field'] == 'diet.allergy_severities');
    check(
      gradeField.obj('metadata')['source'] == 'manual' &&
          gradeField.obj('value')['milk'] == 'severe' &&
          gradedProfile.obj('target')['id'] ==
              originalDietProfile.obj('target')['id'],
      'allergy grade provenance is recorded without rewriting the nutritional target',
    );
    final constrained = await api.post('/recommendations/meals', {
      'meal_type': 'dinner',
      'scenario': 'self_cook',
    });
    var checkedRecipes = 0;
    for (final item in constrained.rows('items')) {
      final recipe = await api.get('/recipes/${item['candidate_ref_id']}');
      if (recipe
          .rows('ingredients')
          .any((row) => ['rice', 'beef', 'yogurt'].contains(row['food_id']))) {
        throw StateError(
          'A recommendation violated the confirmed restrictions',
        );
      }
      checkedRecipes++;
    }
    check(
      checkedRecipes > 0,
      'recommendations apply the latest allergy and ingredient restrictions before ranking',
    );
    final beforeWeights = await api.get('/profile');
    final weightedBody = <String, dynamic>{
      'version': beforeWeights['preferences_version'],
      'allergies': [],
      'allergy_severities': {},
      'restrictions': [],
      'preferences': [
        {'category': 'cuisine', 'value_code': 'western', 'weight': .625},
        {'category': 'scenario', 'value_code': 'takeout', 'weight': .375},
      ],
      'dining': {
        'max_cost_cny': 100,
        'max_cook_minutes': 60,
        'flavors': ['清淡'],
        'flavor_weights': {'清淡': -.375},
        'preferred_scenario': 'any',
      },
    };
    final weightedPreview = await api.post(
      '/preferences/preview',
      weightedBody,
    );
    final weightedState = await api.put('/preferences', {
      ...weightedBody,
      'preview_fingerprint': weightedPreview['input_fingerprint'],
    });
    check(
      weightedState.obj('dining')['flavor_weights']['清淡'] == -.375 &&
          weightedState.obj('dining')['preferred_scenario'] == 'any',
      'precise flavor priorities and cross scenario mode survive confirmed preference writes',
    );
    final weightedRecommendations = await api.post('/recommendations/meals', {
      'meal_type': 'dinner',
    });
    check(
      weightedRecommendations.rows('items').isNotEmpty &&
          weightedRecommendations
              .rows('items')
              .every(
                (row) =>
                    row
                        .s('ranking_version')
                        .startsWith('recommend-v4-preferences-') &&
                    row['preference_evidence'] is List &&
                    row['recipe_features'] is Map,
              ),
      'recommendations expose versioned matching evidence and frozen recipe tags',
    );
    final weightField = (await api.get('/profile/fields'))
        .rows('items')
        .singleWhere((row) => row['field'] == 'dining.flavor_weights');
    check(
      weightField.obj('value')['清淡'] == -.375 &&
          weightField.obj('metadata')['source'] == 'manual' &&
          weightedState.obj('target')['id'] ==
              beforeWeights.obj('target')['id'],
      'flavor priority provenance is recorded without changing the nutrition target',
    );
    final beforePreferences = await api.get('/profile');
    final preferenceBody = <String, dynamic>{
      'version': beforePreferences['preferences_version'],
      'allergies': [],
      'allergy_severities': {},
      'restrictions': [],
      'preferences': [],
      'dining': {
        'flavors': ['清淡'],
        'flavor_weights': {'清淡': 1},
        'preferred_scenario': 'self_cook',
        'max_cost_cny': 100,
        'max_cook_minutes': 60,
      },
    };
    final preferencePreview = await api.post(
      '/preferences/preview',
      preferenceBody,
    );
    await api.put('/preferences', {
      ...preferenceBody,
      'preview_fingerprint': preferencePreview['input_fingerprint'],
    });
    final oldWeightedResult = await api.get(
      '/recommendations/${weightedRecommendations.obj('session')['id']}',
    );
    check(
      jsonEncode(
            oldWeightedResult.rows('items').first['preference_evidence'],
          ) ==
          jsonEncode(
            weightedRecommendations.rows('items').first['preference_evidence'],
          ),
      'changing preferences does not rewrite the historical matching evidence',
    );
    final currentPriorityState = await api.get('/profile');
    try {
      await api.post('/preferences/preview', {
        ...preferenceBody,
        'version': currentPriorityState['preferences_version'],
        'preferences': [
          {'category': 'unsupported', 'value_code': 'unknown', 'weight': 1},
        ],
      });
      throw StateError(
        'An unsupported preference must not silently do nothing',
      );
    } on ApiException catch (error) {
      check(
        error.status == 400 &&
            (await api.get('/profile'))['preferences_version'] ==
                currentPriorityState['preferences_version'],
        'unsupported weighted preferences are rejected without changing active settings',
      );
    }
    try {
      await api.put('/preferences', {
        'version': beforePreferences['preferences_version'],
        'allergies': ['milk'],
        'preview_fingerprint': preferencePreview['input_fingerprint'],
        'restrictions': [],
        'preferences': [],
      });
      throw StateError('A stale preference edit must fail');
    } on ApiException catch (error) {
      check(
        error.status == 409 && error.code == 'VERSION_CONFLICT',
        'stale preference writes cannot replace current restrictions',
      );
    }
    final beforeTraining = await api.get('/profile');
    final trainingCatalog = await api.get('/training-profile/catalog');
    check(
      trainingCatalog.obj('goals').containsKey('strength') &&
          (trainingCatalog['exercises'] as List).contains('卧推'),
      'training catalogue exposes independent goals and standard exercise names',
    );
    final configuredTraining = await api.put('/training-profile', {
      'version': beforeTraining.obj('training')['version'],
      'goal_type': 'strength',
      'level': 'advanced',
      'days_per_week': 7,
      'session_minutes': 120,
      'active_kcal_goal': 300,
      'equipment': trainingCatalog['equipment'],
      'equipment_confirmed': true,
      'pain_notes': '合成训练提醒',
      'liked_exercises': ['卧推'],
      'avoided_exercises': ['深蹲'],
      'limitations': [],
    });
    check(
      configuredTraining.obj('training')['goal_type'] == 'strength' &&
          configuredTraining.obj('goal')['id'] ==
              beforeTraining.obj('goal')['id'],
      'training goal and pain reminders persist without changing the nutrition stage',
    );
    check(
      (await api.get('/training-plans?profile=true')).rows('items').isEmpty,
      'personal plan filtering respects an explicitly avoided exercise',
    );
    await api.put('/training-profile', {
      'version': configuredTraining.obj('training')['version'],
      'avoided_exercises': [],
    });
    final personalPlans = (await api.get(
      '/training-plans?profile=true',
    )).rows('items');
    check(
      personalPlans.length == 1 &&
          personalPlans.single['code'] == 'PLAN-05' &&
          personalPlans.single.obj('profile_match')['matches'] == true,
      'confirmed equipment, independent goal, level, days and duration select the matching official plan',
    );
    final painField = (await api.get('/profile/fields'))
        .rows('items')
        .singleWhere((row) => row['field'] == 'training.pain_notes');
    check(
      painField['value'] == '合成训练提醒' &&
          painField.obj('metadata')['source'] == 'manual',
      'training pain notes have field provenance while remaining advisory',
    );
    try {
      await api.put('/training-profile', {
        'version': beforeTraining.obj('training')['version'],
        'equipment': ['哑铃'],
      });
      throw StateError('A stale training preference edit must fail');
    } on ApiException catch (error) {
      check(
        error.status == 409 && error.code == 'VERSION_CONFLICT',
        'stale training writes cannot replace the current schedule',
      );
    }
    final originalMetabolism = await api.get('/profile');
    final manualSettings = {
      'version': originalMetabolism.obj('metabolism')['version'],
      'bmr_method': 'manual',
      'target_eligibility': 'eligible',
      'manual_bmr_kcal': 1500.25,
      'activity_factor_override': 1.5,
      'locked_fields': {'kcal': 1800.5, 'protein_g': 110.25, 'water_ml': 2600},
    };
    final metabolicPreview = await api.post(
      '/metabolism/preview',
      manualSettings,
    );
    check(
      (await api.get('/profile')).obj('target')['id'] ==
          originalMetabolism.obj('target')['id'],
      'metabolic preview does not change the effective target',
    );
    final manuallyConfigured = await api.put('/metabolism', {
      ...manualSettings,
      'preview_fingerprint': metabolicPreview['input_fingerprint'],
    });
    check(
      manuallyConfigured.obj('target')['bmr_kcal'] == 1500.25 &&
          manuallyConfigured.obj('target')['protein_g'] == 110.25,
      'confirmed manual BMR and nutrient locks retain their input precision',
    );
    final remeasured = await api.post('/measurements', {
      'version': manuallyConfigured['measurements_version'],
      'weight_kg': 70,
      'body_fat_pct': 20,
    });
    check(
      remeasured.obj('target')['kcal'] == 1800.5 &&
          remeasured.obj('target')['protein_g'] == 110.25,
      'automatic recalculation keeps confirmed nutrient locks',
    );
    final restoredSettings = {
      'version': remeasured.obj('metabolism')['version'],
      'bmr_method': 'mifflin',
      'target_eligibility': 'eligible',
      'manual_bmr_kcal': null,
      'activity_factor_override': null,
      'locked_fields': <String, dynamic>{},
    };
    final restorePreview = await api.post(
      '/metabolism/preview',
      restoredSettings,
    );
    final automaticAgain = await api.put('/metabolism', {
      ...restoredSettings,
      'preview_fingerprint': restorePreview['input_fingerprint'],
    });
    check(
      automaticAgain.obj('target')['algorithm_version'] == 'mifflin-v1' &&
          automaticAgain.obj('target').obj('locked_fields').isEmpty,
      'explicitly unlocking targets restores automatic allocation',
    );
    final pausedSettings = {
      ...restoredSettings,
      'version': automaticAgain.obj('metabolism')['version'],
      'target_eligibility': 'pregnancy_lactation',
    };
    final pausePreview = await api.post('/metabolism/preview', pausedSettings);
    final paused = await api.put('/metabolism', {
      ...pausedSettings,
      'preview_fingerprint': pausePreview['input_fingerprint'],
    });
    final pausedDay = await api.get('/analytics/days?date=$day');
    check(
      paused['target'] == null && pausedDay['has_target'] == false,
      'a declared excluded scope suspends the effective target and daily calorie budget',
    );
    try {
      await api.post('/recommendations/meals', {'meal_type': 'dinner'});
      throw StateError(
        'An excluded scope must not receive automatic meal plans',
      );
    } on ApiException catch (error) {
      check(
        error.status == 409 && error.code == 'TARGET_NOT_APPLICABLE',
        'excluded scopes cannot bypass the gate through meal recommendation defaults',
      );
    }
    final resumeSettings = {
      ...pausedSettings,
      'version': paused.obj('metabolism')['version'],
      'target_eligibility': 'eligible',
    };
    final resumePreview = await api.post('/metabolism/preview', resumeSettings);
    check(
      (await api.get('/profile'))['target'] == null &&
          resumePreview['proposed_target'] != null,
      'reenabling target calculation remains read-only until explicitly confirmed',
    );
    await api.put('/metabolism', {
      ...resumeSettings,
      'preview_fingerprint': resumePreview['input_fingerprint'],
    });
    final clockBody = <String, dynamic>{
      'version': (await api.get('/measurements'))['version'],
      'weight_kg': 70,
      'measured_at': '2019-02-01T00:00:00.000000001Z',
    };
    final clockKey = operationKey();
    await api.post('/measurements', {
      ...clockBody,
      'measured_at': '2019-02-01T00:00:00.000000002Z',
    }, operationKey());
    await api.post('/measurements', clockBody, clockKey);
    final clockHistory = (await api.get('/measurements?limit=100'))
        .rows('items')
        .where((row) => row.s('measured_at').startsWith('2019-02-01'))
        .toList();
    check(
      clockHistory.length == 2 &&
          clockHistory[0]['measured_at'] ==
              '2019-02-01T00:00:00.000000002+00:00' &&
          clockHistory[1]['measured_at'] ==
              '2019-02-01T00:00:00.000000001+00:00',
      'measurement history retains nanoseconds and orders instants before insertion order',
    );
    final equivalentClock = {
      ...clockBody,
      'measured_at': '2019-02-01T08:00:00.000000001+08:00',
    };
    try {
      await api.post('/measurements/preview', equivalentClock);
      throw StateError(
        'A duplicate manual instant must not become a new confirmable record',
      );
    } on ApiException catch (error) {
      check(
        error.status == 409 && error.code == 'MEASUREMENT_TIME_CONFLICT',
        'equivalent timezone representations cannot create another manual measurement',
      );
    }
    final clockCount = (await api.get('/measurements')).n('total');
    await api.post('/measurements', equivalentClock, clockKey);
    check(
      (await api.get('/measurements')).n('total') == clockCount,
      'same-key measurement retries preserve normalized nanosecond content',
    );
    final beforeHistory = await api.get('/measurements?limit=20');
    final cursorFirst = await api.get('/measurements?limit=1');
    final cursorSecond = await api.get(
      '/measurements?limit=1&cursor=${Uri.encodeQueryComponent(cursorFirst.s('next_cursor'))}',
    );
    check(
      cursorFirst['history_version'] == cursorSecond['history_version'] &&
          cursorFirst.rows('items').single['id'] !=
              cursorSecond.rows('items').single['id'],
      'measurement cursor pages one history snapshot without repeating the first row',
    );
    final beforeBackfill = await api.get('/profile');
    final backfill = PendingWrite('/measurements', {
      'version': beforeHistory['version'],
      'weight_kg': 69,
      'waist_cm': 82.5,
      'measured_at': '2020-01-01T00:00:00Z',
    });
    await backfill.send(api);
    await backfill.send(api);
    try {
      await api.get(
        '/measurements?limit=1&cursor=${Uri.encodeQueryComponent(cursorFirst.s('next_cursor'))}',
      );
      throw StateError(
        'A history cursor must not survive an intervening backfill',
      );
    } on ApiException catch (error) {
      check(
        error.status == 409 && error.code == 'VERSION_CONFLICT',
        'measurement backfill invalidates old cursors rather than mixing pages',
      );
    }
    final history = await api.get('/measurements?limit=20');
    final afterBackfill = await api.get('/profile');
    check(
      history.n('total') == beforeHistory.n('total') + 1 &&
          history
              .rows('items')
              .any(
                (row) =>
                    row['waist_cm'] == 82.5 &&
                    row['measured_at'] == '2020-01-01T00:00:00+00:00',
              ),
      'measurement retries preserve historical time and waist without adding a duplicate',
    );
    check(
      afterBackfill.obj('measurement')['id'] ==
              beforeBackfill.obj('measurement')['id'] &&
          afterBackfill.obj('target')['id'] ==
              beforeBackfill.obj('target')['id'],
      'historical backfill does not replace the latest weight or its target snapshot',
    );
    final calibrationState = await api.get('/metabolism/calibrations');
    final outlierBody = <String, dynamic>{
      'version': beforeHistory['version'],
      'weight_kg': 90,
      'waist_cm': 100,
      'measured_at': '2020-01-02T00:00:00Z',
    };
    final outlierPreview = await api.post('/measurements/preview', outlierBody);
    check(
      outlierPreview.obj('review')['requires_review'] == true &&
          (await api.get('/measurements')).n('total') == history.n('total'),
      'measurement preview flags historical jumps without writing any record',
    );
    try {
      await api.post('/measurements', outlierBody);
      throw StateError('An unreviewed measurement jump must not be saved');
    } on ApiException catch (error) {
      check(
        error.status == 409 && error.code == 'MEASUREMENT_REVIEW_REQUIRED',
        'measurement jumps require explicit preview confirmation',
      );
    }
    final reviewedBody = <String, dynamic>{
      ...outlierBody,
      'review_fingerprint': outlierPreview['input_fingerprint'],
    };
    try {
      await api.post('/measurements', {...reviewedBody, 'weight_kg': 91});
      throw StateError(
        'Edited measurements must not reuse a review confirmation',
      );
    } on ApiException catch (error) {
      check(
        error.status == 409 && error.code == 'VERSION_CONFLICT',
        'review confirmation binds the actual entered values',
      );
    }
    final reviewedKey = operationKey();
    await api.post('/measurements', reviewedBody, reviewedKey);
    await api.post('/measurements', reviewedBody, reviewedKey);
    final reviewedHistory = await api.get('/measurements');
    final reviewedRow = reviewedHistory
        .rows('items')
        .singleWhere((row) => row['weight_kg'] == 90);
    check(
      reviewedHistory.n('total') == history.n('total') + 1 &&
          reviewedRow['waist_cm'] == 100 &&
          reviewedRow['source_type'] == 'manual' &&
          reviewedRow.obj('measurement_review')['requires_review'] == true,
      'confirmed measurements retain original values and retries append only once',
    );
    check(
      (await api.get('/profile')).obj('measurement')['id'] ==
          beforeBackfill.obj('measurement')['id'],
      'reviewing a historical jump does not replace the current measurement',
    );
    final periodStart = userToday().subtract(const Duration(days: 14));
    for (var index = 0; index < 14; index++) {
      final date = dayString(periodStart.add(Duration(days: index)));
      final fatMass = 15 - index * 0.04, weight = 70 - index * 0.04;
      await api.post('/measurements', {
        'version': afterBackfill['measurements_version'],
        'weight_kg': weight,
        'body_fat_pct': fatMass / weight * 100,
        'measured_at': '${date}T04:00:00Z',
      }, operationKey());
      await api.post('/meals', {
        'local_date': date,
        'meal_type': 'lunch',
        'status': 'CONSUMED',
        'items': [
          {
            'display_name': 'Synthetic full-day intake',
            'amount': 1,
            'unit': '份',
            'kcal': 2000,
          },
        ],
      }, operationKey());
    }
    final calibrationBody = {
      'version': calibrationState.obj('metabolism')['version'],
      'action': 'calibrate',
      'days': 14,
      'intake_complete': false,
      'measurements_reviewed': false,
    };
    final unchecked = await api.post(
      '/metabolism/calibrations/preview',
      calibrationBody,
    );
    check(
      unchecked['can_apply'] == false &&
          unchecked.obj('snapshot').obj('result')['tdee_kcal'] == 2377.6,
      'observed calibration can be inspected before explicit completeness and measurement review',
    );
    final reviewed = {
      ...calibrationBody,
      'intake_complete': true,
      'measurements_reviewed': true,
    };
    final observedPreview = await api.post(
      '/metabolism/calibrations/preview',
      reviewed,
    );
    check(
      observedPreview['can_apply'] == true &&
          (await api.get('/profile')).obj('target')['id'] ==
              afterBackfill.obj('target')['id'],
      'calibration preview preserves the current effective target',
    );
    await api.post('/meals', {
      'local_date': dayString(periodStart),
      'meal_type': 'snack',
      'status': 'CONSUMED',
      'items': [
        {
          'display_name': 'Synthetic corrected intake',
          'amount': 1,
          'unit': '份',
          'kcal': 100,
        },
      ],
    }, operationKey());
    try {
      await api.post('/metabolism/calibrations', {
        ...reviewed,
        'preview_fingerprint': observedPreview['input_fingerprint'],
      });
      throw StateError(
        'Changed source intake must invalidate the calibration preview',
      );
    } on ApiException catch (error) {
      check(
        error.status == 409 && error.code == 'VERSION_CONFLICT',
        'a new consumed meal invalidates a previously reviewed calibration',
      );
    }
    final refreshedCalibration = await api.post(
      '/metabolism/calibrations/preview',
      reviewed,
    );
    final calibrated = await api.post('/metabolism/calibrations', {
      ...reviewed,
      'preview_fingerprint': refreshedCalibration['input_fingerprint'],
    });
    check(
      calibrated.obj('metabolism')['tdee_method'] == 'trend' &&
          calibrated.obj('calibration')['tdee_kcal'] == 2384.8 &&
          calibrated.obj('target')['calibration_id'] ==
              calibrated.obj('calibration')['id'],
      'confirmed observed energy balance creates a versioned calibrated target',
    );
    final calibrationId = calibrated.obj('calibration')['id'];
    final calibrationDetail = await api.get(
      '/metabolism/calibrations/$calibrationId',
    );
    check(
      calibrationDetail.obj('snapshot').rows('used_measurements').length ==
              14 &&
          calibrationDetail.obj('snapshot').rows('daily_intake').length == 14,
      'historical calibration retains the reviewed daily intake and measured-source snapshot',
    );
    final activityBody = {
      'version': calibrated.obj('metabolism')['version'],
      'action': 'use_activity_factor',
    };
    final activityPreview = await api.post(
      '/metabolism/calibrations/preview',
      activityBody,
    );
    final returnedToActivity = await api.post('/metabolism/calibrations', {
      ...activityBody,
      'preview_fingerprint': activityPreview['input_fingerprint'],
    });
    check(
      returnedToActivity.obj('metabolism')['tdee_method'] == 'activity' &&
          returnedToActivity.obj('target')['calibration_id'] == null,
      'an explicitly confirmed source change restores activity-factor estimation',
    );
    final before = await api.get('/nutrition/days/$day');
    final baseline = before.obj('summary').obj('energy').n('intake_kcal');
    final meal = PendingWrite('/meals', {
      'local_date': day,
      'meal_type': 'breakfast',
      'status': 'PLANNED',
      'items': [
        {
          'display_name': 'QA 米饭',
          'amount': 100,
          'unit': 'g',
          'grams': 100,
          'kcal': 116,
          'carb_g': 25.9,
          'protein_g': 2.6,
        },
      ],
    });
    final created = await meal.send(api), retried = await meal.send(api);
    check(
      created['id'] == retried['id'],
      'meal retries keep the same record ID',
    );
    final planned = await api.get('/nutrition/days/$day');
    check(
      planned.obj('summary').obj('energy').n('intake_kcal') == baseline,
      'planned meals do not count as actual intake',
    );
    await api.patch('/meals/${created['id']}', {
      'status': 'CONSUMED',
      'version': created['version'],
    });
    final eaten = await api.get('/nutrition/days/$day');
    check(
      eaten.obj('summary').obj('energy').n('intake_kcal') == baseline + 116,
      'PATCH confirmation updates actual intake',
    );
    check(
      eaten.obj('summary').n('incomplete_macro_items') > 0,
      'unknown fat remains incomplete instead of an explicit zero',
    );
    final waterBefore = eaten.obj('summary').n('water_ml');
    final water = PendingWrite('/water-logs', {
      'local_date': day,
      'amount_ml': 300,
    });
    await water.send(api);
    await water.send(api);
    check(
      (await api.get('/nutrition/days/$day')).obj('summary').n('water_ml') ==
          waterBefore + 300,
      'water retries do not double-count',
    );
    try {
      await api.patch('/meals/${created['id']}', {
        'version': created['version'],
        'note': 'stale phone edit',
      });
      throw StateError('A stale meal edit must fail');
    } on ApiException catch (error) {
      check(
        error.status == 409 && error.code == 'VERSION_CONFLICT',
        'stale meal edits are rejected without replacing the current meal',
      );
    }
    final currentMeal = await api.get('/meals/${created['id']}');
    final removed = await api.delete('/meals/${created['id']}', {
      'version': currentMeal['version'],
    });
    final restored = await api.post('/meals/${created['id']}/restore', {
      'version': removed['version'],
    });
    check(
      restored['status'] == 'CONSUMED' &&
          restored['version'] != currentMeal['version'],
      'versioned deletion and undo preserve the consumed meal',
    );
    try {
      await api.put('/water-logs/days/$day', {
        'version': eaten.obj('summary')['water_version'],
        'total_ml': waterBefore.toInt(),
      });
      throw StateError('A water correction from before the addition must fail');
    } on ApiException catch (error) {
      check(
        error.status == 409 && error.code == 'VERSION_CONFLICT',
        'a stale water total cannot erase a newer addition',
      );
    }
    final currentWater = await api.get('/water-logs/days/$day');
    final adjusted = await api.put('/water-logs/days/$day', {
      'version': currentWater['version'],
      'total_ml': currentWater.n('total_ml').toInt() + 100,
    });
    check(
      adjusted.n('total_ml') == waterBefore + 400 &&
          adjusted['version'] != currentWater['version'],
      'explicitly reloading the current water version permits a new correction',
    );
    final estimate = await api.post('/workouts/estimate', {
      'workout_type': 'running',
      'intensity': 'moderate',
      'minutes': 20,
    });
    check(
      estimate.n('kcal') > 0 && estimate['weight_source'] == 'measurement',
      'workout estimate uses measured weight',
    );
    final workout = PendingWrite('/workouts', {
      'version': (await api.get('/workouts/context'))['version'],
      'local_date': day,
      'workout_type': 'strength',
      'minutes': 30,
      'sets': [
        {
          'exercise_name': '卧推',
          'set_no': 1,
          'weight_kg': 20,
          'reps': 10,
          'completed': true,
        },
        {
          'exercise_name': '平板支撑',
          'set_no': 1,
          'weight_kg': null,
          'reps': 0,
          'duration_sec': 20,
          'completed': true,
        },
      ],
    });
    final saved = await workout.send(api), again = await workout.send(api);
    check(
      saved['id'] == again['id'],
      'workout retries keep the same record ID',
    );
    check(
      saved.obj('calculation_inputs').n('weight_kg') > 0 &&
          saved.obj('calculation_inputs')['measurement_id'] is String,
      'workout stores its actual measurement and MET calculation inputs',
    );
    try {
      await api.post('/workouts', {
        ...workout.payload,
        'minutes': 99,
      }, workout.key);
      throw StateError('A workout request key must not accept changed content');
    } on ApiException catch (error) {
      check(
        error.status == 409,
        'changed workout content cannot reuse the original request key',
      );
    }
    final fitness = await api.get('/fitness/days/$day');
    check(
      fitness.obj('summary').n('training_volume') >= 200,
      'external load contributes volume while timed bodyweight does not',
    );
    final advice = await api.get('/workouts/${saved['id']}/recovery');
    check(
      advice.rows('advice').isNotEmpty,
      'post-workout nutrition advice uses the existing endpoint',
    );
    final plans = (await api.get('/training-plans')).rows('items');
    check(
      plans.length >= 6,
      'all six official training plans remain available',
    );
    final enrollmentBody = <String, dynamic>{
      'start_date': day,
      'training_version': (await api.get(
        '/profile',
      )).obj('training')['version'],
    };
    final enrollmentKey = operationKey();
    final enrollment = await api.post(
      '/training-plans/${plans.first['id']}/enroll',
      enrollmentBody,
      enrollmentKey,
    );
    final enrollmentRetry = await api.post(
      '/training-plans/${plans.first['id']}/enroll',
      enrollmentBody,
      enrollmentKey,
    );
    check(
      enrollmentRetry['id'] == enrollment['id'],
      'an enrollment retry returns the same schedule instead of stopping and recreating it',
    );
    try {
      await api.post(
        '/training-plans/${plans.last['id']}/enroll',
        enrollmentBody,
        enrollmentKey,
      );
      throw StateError('An enrollment key must not select a different plan');
    } on ApiException catch (error) {
      check(
        error.status == 409,
        'an enrollment request key cannot be reused for another plan',
      );
    }
    final active = await api.get('/training-plans/active?date=$day'),
        session = active.obj('today_session');
    check(
      session.isNotEmpty && session['status'] == 'SCHEDULED',
      'plan enrollment creates a scheduled session',
    );
    await api.put('/training-profile', {
      'version': enrollmentBody['training_version'],
      'pain_notes': '最新合成训练提醒',
    });
    final reminded = await api.get('/training-plans/active?date=$day');
    check(
      (reminded.obj('training_snapshot')['notes'] as List).contains('合成训练提醒') &&
          (reminded.obj('current_training_context')['notes'] as List).contains(
            '最新合成训练提醒',
          ),
      'enrollment evidence stays frozen while session reminders read the latest training notes',
    );
    try {
      await api.post(
        '/training-plans/${plans.first['id']}/enroll',
        enrollmentBody,
        operationKey(),
      );
      throw StateError(
        'A stale training confirmation must not replace an active plan',
      );
    } on ApiException catch (error) {
      check(
        error.status == 409 &&
            (await api.get('/training-plans/active'))['id'] == enrollment['id'],
        'a stale training version cannot stop or replace the active enrollment',
      );
    }
    final sets = <Json>[];
    for (final text in session['exercises'] as List) {
      final p = Prescription.parse(text.toString());
      for (var i = 0; i < p.sets; i++) {
        sets.add({
          'exercise_name': p.name,
          'set_no': i + 1,
          'weight_kg': null,
          'reps': p.timed ? 0 : p.amount,
          if (p.timed) 'duration_sec': p.amount,
          'completed': true,
        });
      }
    }
    await api.post('/workouts', {
      'version': (await api.get('/workouts/context'))['version'],
      'local_date': day,
      'workout_type': session['minimum_duration_minutes'] == null
          ? 'strength'
          : 'walking',
      'minutes': session['minimum_duration_minutes'] ?? 40,
      'sets': session['minimum_duration_minutes'] == null ? sets : [],
      'plan_session_id': session['id'],
      'session_version': session['session_version'],
    }, operationKey());
    check(
      (await api.get(
            '/training-plans/active?date=$day',
          )).obj('today_session')['status'] ==
          'COMPLETED',
      'prescribed session records complete with correct units',
    );
    final recommended = await api.post('/recommendations/meals', {
      'local_date': day,
      'meal_type': 'lunch',
      'scenario': 'self_cook',
    });
    check(
      recommended.rows('items').isNotEmpty,
      'recommendation list returns valid candidates',
    );
    final candidate = recommended.rows('items').first;
    final recipe = await api.get('/recipes/${candidate['candidate_ref_id']}');
    check(
      recipe.rows('ingredients').isNotEmpty &&
          (recipe['instructions'] as List).isNotEmpty,
      'cooking recipe includes ingredients and instructions',
    );
    final accepted = await api.post(
      '/recommendations/${candidate['id']}/accept',
      {'servings': .5},
    );
    final acceptedAgain = await api.post(
      '/recommendations/${candidate['id']}/accept',
      {'servings': .5},
    );
    check(
      accepted['meal_id'] == acceptedAgain['meal_id'] &&
          accepted['status'] == 'PLANNED',
      'half-portion recommendation prelogs once',
    );
    final query = 'start=$day&end=$day';
    final energy = await api.get('/analytics/energy?$query&granularity=day');
    check(
      energy.rows('series').single.n('intake_kcal') == baseline + 116,
      'analytics agrees with consumed food ledger',
    );
    check(
      (await api.get('/analytics/macros?$query')).n('incomplete_items') > 0,
      'period macro analysis keeps missing-value provenance',
    );
    check(
      (await api.get(
            '/analytics/body-composition?$query',
          )).rows('series').single.n('weight_kg') ==
          70,
      'body composition includes recorded weight',
    );
    await api.get('/analytics/habits?$query');
    final diagnosis = await api.post('/analytics/diagnostics', {
      'start': day,
      'end': day,
    });
    check(
      (diagnosis['advice'] as List).isNotEmpty && diagnosis['version'] != null,
      'AI/rule diagnosis retains versioned output',
    );
    final pdf = await api.report('day', day);
    check(
      pdf.length > 1000,
      'PDF report downloads through the Flutter API client',
    );
    check(
      (await api.get('/privacy/export?category=profile')).isNotEmpty,
      'profile data export remains available',
    );
    check(
      (await api.get(
        '/privacy/delete-preview?category=diet',
      )).s('confirmation_phrase').isNotEmpty,
      'deletion still requires preview and confirmation phrase',
    );
    final bodyConnection = await api.post('/devices', {
      'provider': 'manual_device_import',
      'scopes': ['body_weight'],
    });
    final bodyPath = '/devices/${bodyConnection['id']}';
    Json source(int revision) => {
      'record_id': 'synthetic-weight',
      'app_id': 'qa.synthetic.scale',
      'last_modified_at': '2017-01-0${revision + 1}T01:00:00Z',
      'client_record_id': 'synthetic-client-record',
      'client_record_version': revision,
      'recording_method': 3,
      'device': {'type': 4, 'manufacturer': 'Synthetic', 'model': 'QA'},
    };
    Json bodySample(int revision) => {
      'external_id': 'synthetic-weight',
      'sample_type': 'body_weight',
      'start_at': '2017-01-01T00:00:00.000000001Z',
      'local_date': '2017-01-01',
      'value': 69 + revision,
      'source_metadata': source(revision),
    };
    final healthConnection = await api.post('/devices', {
      'provider': 'health_connect',
      'scopes': [
        'android.permission.health.READ_WEIGHT',
        'android.permission.health.READ_HEALTH_DATA_HISTORY',
      ],
    });
    final syncPath = '/devices/${healthConnection['id']}';
    Future<Json> weightState() async => (await api.get(
      '$syncPath/body-sync',
    )).rows('items').singleWhere((row) => row['record_type'] == 'body_weight');
    final fullCursor = <String, dynamic>{
      'phase': 'CHANGES',
      'changes_token': 'qa-base',
      'page_token': null,
      'run_id': 'a' * 32,
      'start_at': null,
      'end_at': '2021-01-01T00:00:00Z',
      'history_mode': 'all',
    };
    final firstSyncBody = <String, dynamic>{
      'samples': [
        bodySample(1)..['external_id'] = 'hc-weight-synthetic-weight',
      ],
      'sync_page': {
        'record_type': 'body_weight',
        'version': (await weightState())['version'],
        'before_cursor': null,
        'after_cursor': fullCursor,
        'complete': false,
      },
    };
    final syncKey = operationKey();
    final firstPage = await api.post(
      '$syncPath/samples',
      firstSyncBody,
      syncKey,
    );
    final repeatedPage = await api.post(
      '$syncPath/samples',
      firstSyncBody,
      syncKey,
    );
    check(
      firstPage['imported'] == 1 &&
          repeatedPage['sync_version'] == firstPage['sync_version'] &&
          (await weightState())['pages'] == 1,
      'body snapshot retry preserves one committed page and original receipt',
    );
    var syncState = await weightState();
    final caughtUp = {
      ...fullCursor,
      'changes_token': 'qa-tail',
      'run_id': null,
    };
    await api.post('$syncPath/samples', {
      'samples': [],
      'sync_page': {
        'record_type': 'body_weight',
        'version': syncState['version'],
        'before_cursor': syncState['cursor'],
        'after_cursor': caughtUp,
        'complete': true,
      },
    }, operationKey());
    check(
      (await weightState())['status'] == 'SUCCEEDED',
      'body full snapshot completes only after change catchup',
    );
    final visibleConnection = (await api.get(
      '/devices',
    )).rows('items').singleWhere((row) => row['id'] == healthConnection['id']);
    check(
      !jsonEncode(visibleConnection).contains('qa-tail') &&
          (visibleConnection['body_sync'] as List).any(
            (row) => row['status'] == 'SUCCEEDED',
          ),
      'ordinary device status exposes body progress without platform tokens',
    );
    syncState = await weightState();
    await api.post('$syncPath/samples', {
      'samples': [
        {
          'external_id': 'hc-weight-synthetic-weight',
          'sample_type': 'body_weight',
          'deleted': true,
        },
      ],
      'sync_page': {
        'record_type': 'body_weight',
        'version': syncState['version'],
        'before_cursor': syncState['cursor'],
        'after_cursor': {...caughtUp, 'changes_token': 'qa-deleted'},
        'complete': true,
      },
    }, operationKey());
    check(
      (await api.get('$syncPath/body-history'))['total'] == 0,
      'platform deletion atomically clears body source versions and advances progress',
    );
    syncState = await weightState();
    final resetBody = <String, dynamic>{
      'record_type': 'body_weight',
      'version': syncState['version'],
    };
    final resetKey = operationKey();
    final reset = await api.post(
      '$syncPath/body-sync/reset',
      resetBody,
      resetKey,
    );
    final resetAgain = await api.post(
      '$syncPath/body-sync/reset',
      resetBody,
      resetKey,
    );
    check(
      reset['version'] == resetAgain['version'] &&
          (await weightState())['cursor'] == null,
      'explicit body rescan resets once with an idempotent request',
    );
    try {
      await api.post('$syncPath/samples', firstSyncBody, syncKey);
      throw StateError('A prior body sync generation must not replay');
    } on ApiException catch (error) {
      check(
        error.status == 409,
        'body rescan fences an earlier successful page',
      );
    }
    await api.post('$bodyPath/samples', {
      'samples': [bodySample(1)],
    });
    final repeatBody = await api.post('$bodyPath/samples', {
      'samples': [bodySample(1)],
    });
    await api.post('$bodyPath/samples', {
      'samples': [bodySample(2)],
    });
    final received = await api.get('$bodyPath/body-history?limit=1');
    final preceding = await api.get(
      '$bodyPath/body-history?limit=1&cursor=${Uri.encodeQueryComponent(received.s('next_cursor'))}',
    );
    check(
      repeatBody['duplicates'] == 1 &&
          received['total'] == 2 &&
          received.rows('items').single.obj('snapshot')['value'] == 71 &&
          preceding.rows('items').single.obj('snapshot')['value'] == 70 &&
          preceding
                  .rows('items')
                  .single
                  .obj('snapshot')
                  .obj('source_metadata')['app_id'] ==
              'qa.synthetic.scale',
      'source revisions retain both received values and retries do not duplicate history',
    );
    try {
      await api.post('$bodyPath/samples', {
        'samples': [bodySample(1)],
      });
      throw StateError(
        'An older source revision cannot overwrite its successor',
      );
    } on ApiException catch (error) {
      check(
        error.status == 409,
        'old body source revisions cannot overwrite current samples',
      );
    }
    await api.post('$bodyPath/samples', {
      'samples': [bodySample(3)],
    });
    try {
      await api.get(
        '$bodyPath/body-history?limit=1&cursor=${Uri.encodeQueryComponent(received.s('next_cursor'))}',
      );
      throw StateError('Body history pages must not mix received revisions');
    } on ApiException catch (error) {
      check(
        error.status == 409,
        'a new source revision invalidates earlier body history cursors',
      );
    }
    final sourceMeasurements = await api.get('/measurements?limit=100');
    final projections =
        sourceMeasurements
            .rows('items')
            .where(
              (row) =>
                  row['source_type'] == 'manual_device_import' &&
                  row.s('measured_at').startsWith('2017-01-01'),
            )
            .toList()
          ..sort(
            (a, b) => (a['source_revision'] as int).compareTo(
              b['source_revision'] as int,
            ),
          );
    check(
      projections.length == 3 &&
          projections[0]['weight_kg'] == 70 &&
          projections[1]['weight_kg'] == 71 &&
          projections[2]['weight_kg'] == 72 &&
          projections[2]['revision_status'] == 'current' &&
          projections
              .take(2)
              .every((row) => row['revision_status'] == 'superseded') &&
          projections[1]['replaces_measurement_id'] == projections[0]['id'] &&
          projections[2]['replaces_measurement_id'] == projections[1]['id'] &&
          projections[0]['weight_source_version_id'] ==
              preceding.rows('items').single['id'],
      'device measurement corrections append linked projections without replacing prior values',
    );
    final repeatedSource = await api.post('$bodyPath/samples', {
      'samples': [bodySample(3)],
    });
    final afterSourceRetry = await api.get('/measurements?limit=100');
    check(
      repeatedSource['duplicates'] == 1 &&
          afterSourceRetry['total'] == sourceMeasurements['total'] &&
          afterSourceRetry['history_version'] ==
              sourceMeasurements['history_version'],
      'an exact source retry does not append a projection or change its history snapshot',
    );
    final deliveryClock = Stopwatch()..start();
    var delivery = await api.get('/privacy/export?category=diet');
    final loggedEvent = delivery
        .obj('tables')
        .rows('outbox_events')
        .singleWhere(
          (row) =>
              row['event_type'] == 'MealLogged' &&
              row['aggregate_id'] == created['id'],
        );
    bool hasReceipt(Json data) => data
        .obj('tables')
        .rows('outbox_consumptions')
        .any(
          (row) =>
              row['event_id'] == loggedEvent['id'] &&
              row['consumer'] == 'energy-cache-v1',
        );
    while (!hasReceipt(delivery) &&
        deliveryClock.elapsed < const Duration(seconds: 5)) {
      await Future<void>.delayed(const Duration(milliseconds: 50));
      delivery = await api.get('/privacy/export?category=diet');
    }
    check(
      hasReceipt(delivery) &&
          delivery
                  .obj('tables')
                  .rows('outbox_events')
                  .singleWhere(
                    (row) => row['id'] == loggedEvent['id'],
                  )['status'] ==
              'DONE',
      'the running Outbox worker durably acknowledges the meal event once',
    );
    final mealAudits = (await api.get(
      '/privacy/export?category=diet',
    )).obj('tables').rows('audit_logs');
    check(
      {'meal.updated', 'meal.deleted', 'meal.restored'}.every(
            (action) => mealAudits.any((row) => row['action'] == action),
          ) &&
          mealAudits.every(
            (row) =>
                row['entity_type'] == 'meal' &&
                row['request_id'] is String &&
                RegExp(r'^[0-9a-f]{64}$').hasMatch(row.s('before_hash')) &&
                RegExp(r'^[0-9a-f]{64}$').hasMatch(row.s('after_hash')) &&
                row['before_hash'] != row['after_hash'],
          ),
      'meal edit, delete and restore export their server request IDs and state digests',
    );
    final oldFieldState = await api.get('/profile/fields');
    final oldField = oldFieldState
        .rows('items')
        .singleWhere((row) => row['field'] == 'profile.height_cm');
    final oldMeasurementVersion = (await api.get('/measurements'))['version'];
    await api.post('/privacy/delete', {
      'category': 'diet',
      'confirmation_phrase': 'DELETE_DIET',
    });
    check(
      (await api.get(
        '/privacy/export?category=diet',
      )).obj('tables').rows('audit_logs').isEmpty,
      'diet erasure clears its meal operation audit records',
    );
    final erasedQueue = (await api.get(
      '/privacy/export?category=diet',
    )).obj('tables');
    check(
      erasedQueue.rows('outbox_events').isEmpty &&
          erasedQueue.rows('outbox_consumptions').isEmpty,
      'privacy erasure clears pending events and their durable delivery receipts',
    );
    try {
      await workout.send(api);
      throw StateError('An old workout request must not cross data erasure');
    } on ApiException catch (error) {
      check(
        error.status == 409 && error.code == 'VERSION_CONFLICT',
        'privacy erasure rejects an earlier successful workout request',
      );
    }
    try {
      await api.post('/profile/fields/review', {
        'version': oldFieldState['version'],
        'field': oldField['field'],
        'field_version': oldField.obj('metadata')['version'],
        'action': 'review',
      });
      throw StateError('A field review must not cross a personal data erasure');
    } on ApiException catch (error) {
      check(
        error.status == 409,
        'privacy erasure rejects an earlier field review even when its value is unchanged',
      );
    }
    try {
      await api.get('/metabolism/calibrations/$calibrationId');
      throw StateError(
        'Erased intake must not remain in a calibration snapshot',
      );
    } on ApiException catch (error) {
      check(
        error.status == 404 &&
            (await api.get('/profile')).obj('metabolism')['tdee_method'] ==
                'activity',
        'diet erasure removes calibration snapshots while preserving the explicitly restored source',
      );
    }
    try {
      await api.post('/measurements', {
        'version': oldMeasurementVersion,
        'weight_kg': 70,
      }, operationKey());
      throw StateError(
        'A pending measurement must not cross personal data erasure',
      );
    } on ApiException catch (error) {
      check(
        error.status == 409 && error.code == 'VERSION_CONFLICT',
        'an old pending measurement cannot recreate data after erasure',
      );
    }
    try {
      await api.post('/profile/avatar', avatarOriginalBody, avatarOriginalKey);
      throw StateError('Erased data must fence an old avatar request');
    } on ApiException catch (error) {
      check(
        error.status == 409 && error.code == 'VERSION_CONFLICT',
        'privacy erasure rejects an earlier successful avatar request',
      );
    }
    stdout.writeln(
      'Flutter → existing Python server contract verification complete.',
    );
  } finally {
    api.close();
  }
}
