"""Observed two-compartment energy balance, not a future weight predictor."""
from math import sqrt


METHOD_VERSION = 'observed-body-energy-v1'
FAT_KCAL_PER_KG = 39_500 / 4.184
LEAN_KCAL_PER_KG = 7_600 / 4.184


def observed_energy_balance(points: list[dict], mean_intake_kcal: float) -> dict:
    """Fit validated distinct-day paired measurements with adequate coverage."""
    xs = [row['day_index'] for row in points]
    weights = [row['weight_kg'] for row in points]
    fats = [row['weight_kg'] * row['body_fat_pct'] / 100 for row in points]
    energies = [fat * FAT_KCAL_PER_KG + (weight - fat) * LEAN_KCAL_PER_KG
                for weight, fat in zip(weights, fats)]
    n = len(points)
    mean_x = sum(xs) / n
    sxx = sum((x - mean_x) ** 2 for x in xs)
    slopes = []
    for values in (weights, fats, energies):
        mean_y = sum(values) / n
        slopes.append(sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, values)) / sxx)
    mean_energy = sum(energies) / n
    residuals = [y - mean_energy - slopes[2] * (x - mean_x) for x, y in zip(xs, energies)]
    fit_se = sqrt(sum(value ** 2 for value in residuals) / (n - 2) / sxx)
    return {'tdee_kcal': round(mean_intake_kcal - slopes[2], 1),
            'mean_intake_kcal': round(mean_intake_kcal, 1), 'paired_days': n,
            'weight_kg_per_week': round(slopes[0] * 7, 4),
            'fat_mass_kg_per_week': round(slopes[1] * 7, 4),
            'stored_energy_kcal_per_day': round(slopes[2], 1),
            'fit_slope_se_kcal_per_day': round(fit_se, 1),
            'fat_kcal_per_kg': FAT_KCAL_PER_KG, 'lean_kcal_per_kg': LEAN_KCAL_PER_KG}
