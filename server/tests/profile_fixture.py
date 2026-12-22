"""Explicitly declared applicability for disposable synthetic adult fixtures."""
from app.application.profile import metabolism, service


def save_measurement(data: dict) -> dict:
    """Explicitly confirm the entry-review preview for disposable fixture data."""
    preview = service.preview_measurement(data)
    return service.add_measurement(preview['candidate'] | {
        'version': preview['version'], 'review_fingerprint': preview['input_fingerprint']})


def save_preferences(data: dict) -> dict:
    """Follow the product's explicit preview-and-confirm flow on synthetic data."""
    preview = service.preview_preferences(data)
    return service.set_preferences(data | {'preview_fingerprint': preview['input_fingerprint']})


def confirm_nutrition_scope(birth_date: str | None = None) -> dict:
    state = service.get_profile()
    if birth_date is not None:
        state = service.update_profile({'version': state['profile']['version'], 'birth_date': birth_date})
    settings = state['metabolism']
    body = {key: settings[key] for key in ('version', 'bmr_method', 'manual_bmr_kcal',
                                          'activity_factor_override', 'locked_fields')}
    body['target_eligibility'] = 'eligible'
    preview = metabolism.preview(body)
    return metabolism.update(body | {'preview_fingerprint': preview['input_fingerprint']})
