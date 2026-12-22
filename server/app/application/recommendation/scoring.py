"""Versioned, explainable meal ranking after hard safety constraints."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from app.domain.dietary import CUISINES, SPICE_LEVELS, SCENARIOS


DEFAULT_WEIGHTS = {
    "macro": 0.35,
    "calorie": 0.20,
    "preference": 0.15,
    "stage": 0.10,
    "scenario": 0.10,
    "diversity": 0.05,
    "feedback": 0.05,
}


def scoring_config() -> tuple[dict[str, float], str]:
    """Allow a validated local-server override; never accept partial weights."""
    weights = DEFAULT_WEIGHTS.copy()
    raw = os.environ.get("NUTRIPULSE_RECOMMENDATION_WEIGHTS")
    if raw:
        try:
            candidate = json.loads(raw)
            if (not isinstance(candidate, dict) or set(candidate) != set(weights)
                    or any(isinstance(v, bool) or not isinstance(v, (int, float))
                           or not 0 <= v <= 1 for v in candidate.values())
                    or abs(sum(candidate.values()) - 1.0) > 1e-6):
                raise ValueError("weights must contain seven nonnegative values summing to 1")
            weights = {key: float(candidate[key]) for key in DEFAULT_WEIGHTS}
        except (TypeError, ValueError):
            logging.warning("invalid recommendation weights; using defaults")
    digest = hashlib.sha256(json.dumps(weights, sort_keys=True).encode()).hexdigest()[:8]
    return weights, f"recommend-v4-preferences-{digest}"


def _clamp(value: float) -> float:
    return max(0.0, min(100.0, value))


def score_candidate(*, nutrition: dict, desired_kcal: float, macro_gaps: dict,
                    meal_fraction: float, goal_type: str | None, ingredients: list[dict],
                    recipe_flavors: set[str], preferred_flavors: set[str],
                    flavor_weights: dict, recipe_cuisine: str | None, recipe_spice: str | None,
                    recipe_scenario: str, requested_scenario: str,
                    preferences: list[dict], recent_count: int,
                    feedback_type: str | None, weights: dict[str, float]) -> tuple[float, dict, list[dict]]:
    macro_matches = []
    for key in ("carb_g", "protein_g", "fat_g"):
        wanted = max(0.0, float(macro_gaps[key]) * meal_fraction)
        if wanted:
            macro_matches.append(_clamp(100 - abs(float(nutrition[key]) - wanted) / wanted * 100))
    macro = sum(macro_matches) / len(macro_matches) if macro_matches else 50.0
    calorie = _clamp(100 - abs(float(nutrition["kcal"]) - desired_kcal) /
                     max(desired_kcal, 1.0) * 100)

    preference = 50.0
    evidence = []
    ingredient_terms = {str(part["food_id"]).lower() for part in ingredients} | {
        str(part["name"]).lower() for part in ingredients}
    for item in preferences:
        category = item.get("category")
        code, weight = item['value_code'], float(item['weight'])
        feature = {'cuisine': recipe_cuisine, 'spice': recipe_spice, 'scenario': recipe_scenario}.get(category)
        if category in ('like_food', 'dislike_food'):
            matched = code.lower() in ingredient_terms
            change = (25 if category == 'like_food' else -25) * abs(weight) if matched else 0.0
            label = code
        elif category in ('cuisine', 'spice', 'scenario'):
            matched = code == feature if feature is not None else None
            change = 25 * weight if matched and category != 'scenario' else 0.0
            label = {'cuisine': CUISINES, 'spice': SPICE_LEVELS, 'scenario': SCENARIOS}[category].get(code, code)
        else:
            matched, change, label = None, 0.0, code
        preference += change
        evidence.append({'category': category, 'value_code': code, 'label': label, 'weight': weight,
                         'matched': matched, 'contribution': round(change, 4), 'component': 'preference'})
    flavor_total = max(1.0, sum(abs(float(value)) for value in flavor_weights.values()))
    for flavor in sorted(preferred_flavors):
        matched = flavor in recipe_flavors if recipe_flavors else None
        change = 20 * float(flavor_weights[flavor]) / flavor_total if matched else 0.0
        preference += change
        evidence.append({'category': 'flavor', 'value_code': flavor, 'label': flavor, 'weight': flavor_weights[flavor],
                         'matched': matched, 'contribution': round(change, 4), 'component': 'preference'})
    scenario = 100.0
    if requested_scenario == 'any':
        scenario = 50.0
        for item, detail in zip(preferences, evidence):
            if item['category'] == 'scenario' and detail['matched']:
                change = 50 * float(item['weight'])
                scenario += change
                detail.update({'contribution': round(change, 4), 'component': 'scenario'})

    protein_need = max(0.0, float(macro_gaps["protein_g"]) * meal_fraction)
    protein_fit = _clamp(float(nutrition["protein_g"]) / protein_need * 100) if protein_need else 70.0
    if goal_type == "fat_loss":
        stage = 0.7 * protein_fit + 0.3 * _clamp(float(nutrition["fiber_g"]) / 8 * 100)
    elif goal_type == "muscle_gain":
        stage = 0.7 * protein_fit + 0.3 * _clamp(float(nutrition["kcal"]) /
                                                   max(desired_kcal * 0.8, 1) * 100)
    elif goal_type == "recovery":
        carb_need = max(0.0, float(macro_gaps["carb_g"]) * meal_fraction)
        carb_fit = _clamp(float(nutrition["carb_g"]) / carb_need * 100) if carb_need else 70.0
        stage = 0.5 * protein_fit + 0.5 * carb_fit
    elif goal_type == "maintenance":
        stage = 70.0
    else:
        stage = 50.0

    components = {
        "macro": round(macro, 1), "calorie": round(calorie, 1),
        "preference": round(_clamp(preference), 1), "stage": round(_clamp(stage), 1),
        "scenario": round(_clamp(scenario), 1),
        "diversity": round(_clamp(100 - 30 * recent_count), 1),
        "feedback": {None: 100.0, "DISLIKE": 0.0, "REPEATED": 20.0,
                     "UNSUITABLE": 0.0}.get(feedback_type, 100.0),
    }
    total = round(sum(weights[key] * components[key] for key in DEFAULT_WEIGHTS), 1)
    return total, components, evidence
