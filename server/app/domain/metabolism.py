from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

from app.shared.errors import require


ACTIVITY_FACTORS = {
    "sedentary": Decimal("1.2"),
    "light": Decimal("1.375"),
    "moderate": Decimal("1.55"),
    "high": Decimal("1.725"),
    "very_high": Decimal("1.9"),
}
GOAL_ADJUSTMENTS = {
    "fat_loss": Decimal("-400"),
    "maintenance": Decimal("0"),
    "muscle_gain": Decimal("250"),
    "recovery": Decimal("0"),
}
MACRO_RATIOS = {
    "fat_loss": (Decimal("0.45"), Decimal("0.30"), Decimal("0.25")),
    "maintenance": (Decimal("0.50"), Decimal("0.25"), Decimal("0.25")),
    "muscle_gain": (Decimal("0.50"), Decimal("0.30"), Decimal("0.20")),
    "recovery": (Decimal("0.50"), Decimal("0.25"), Decimal("0.25")),
}


def rounded(value: Decimal, digits: str = "1") -> float:
    return float(value.quantize(Decimal(digits), rounding=ROUND_HALF_UP))


@dataclass(frozen=True)
class Targets:
    bmr_kcal: float
    tdee_kcal: float
    target_kcal: float
    carb_g: float
    protein_g: float
    fat_g: float
    algorithm_version: str
    fiber_g: float
    water_ml: int
    locked_fields: dict
    allocation_basis: str
    automatic_floor_applied: bool


def calculate_targets(age: int, height_cm: float, weight_kg: float,
                      formula_sex: str, activity_level: str, goal_type: str) -> Targets:
    require(18 <= age <= 120, "年龄需在 18-120 岁之间")
    require(100 <= height_cm <= 230, "身高需在 100-230 cm 之间")
    require(25 <= weight_kg <= 350, "体重需在 25-350 kg 之间")
    require(formula_sex in ("male", "female"), "请选择计算公式使用的生理性别")
    require(activity_level in ACTIVITY_FACTORS, "无效的活动等级")
    require(goal_type in GOAL_ADJUSTMENTS, "无效的阶段目标")
    bmr = mifflin_bmr(age, height_cm, weight_kg, formula_sex)
    return allocate_targets(bmr, ACTIVITY_FACTORS[activity_level], goal_type, {}, 'mifflin-v1')


def mifflin_bmr(age: int, height_cm: float, weight_kg: float, formula_sex: str) -> Decimal:
    w, h, a = Decimal(str(weight_kg)), Decimal(str(height_cm)), Decimal(age)
    return Decimal(10) * w + Decimal('6.25') * h - Decimal(5) * a + (Decimal(5) if formula_sex == 'male' else Decimal(-161))


def allocate_targets(bmr: Decimal, activity_factor: Decimal, goal_type: str, locks: dict, algorithm: str,
                     *, bmr_is_manual: bool = False, tdee_override: Decimal | None = None,
                     adjustment_override: Decimal | None = None) -> Targets:
    """Allocate validated inputs, retaining every explicitly locked value."""
    tdee = bmr * activity_factor if tdee_override is None else tdee_override
    adjustment = GOAL_ADJUSTMENTS[goal_type] if adjustment_override is None else adjustment_override
    automatic_raw = tdee + adjustment
    automatic = max(Decimal(1200), automatic_raw)
    nutrients = ('carb_g', 'protein_g', 'fat_g')
    factors = dict(zip(nutrients, (Decimal(4), Decimal(4), Decimal(9))))
    locked_energy = sum((Decimal(str(locks[key])) * factors[key] for key in nutrients if key in locks), Decimal(0))
    remaining = [key for key in nutrients if key not in locks]
    if 'kcal' in locks:
        target = Decimal(str(locks['kcal']))
        basis = 'locked_kcal'
    elif not remaining:
        target = locked_energy
        basis = 'locked_macros'
    else:
        target = max(automatic, locked_energy)
        basis = 'locked_macros_minimum' if locked_energy > automatic else 'automatic'
    ratios = dict(zip(nutrients, MACRO_RATIOS[goal_type]))
    values = {key: float(locks[key]) for key in nutrients if key in locks}
    if remaining:
        ratio_sum = sum((ratios[key] for key in remaining), Decimal(0))
        for key in remaining:
            values[key] = rounded((target - locked_energy) * ratios[key] / ratio_sum / factors[key], '0.1')
    return Targets(
        bmr_kcal=float(bmr) if bmr_is_manual else rounded(bmr), tdee_kcal=rounded(tdee),
        target_kcal=float(target) if basis != 'automatic' else rounded(target),
        carb_g=values['carb_g'], protein_g=values['protein_g'], fat_g=values['fat_g'],
        algorithm_version=algorithm + ('+locks-v1' if locks else ''),
        fiber_g=float(locks['fiber_g']) if 'fiber_g' in locks else 25.0,
        water_ml=int(locks['water_ml']) if 'water_ml' in locks else 2400,
        locked_fields=dict(locks), allocation_basis=basis, automatic_floor_applied=automatic_raw < 1200,
    )


def met_kcal(met: float, weight_kg: float, minutes: float) -> float:
    require(1 <= met <= 25, "MET 值需在 1-25 之间")
    require(25 <= weight_kg <= 350, "体重需在 25-350 kg 之间")
    require(1 <= minutes <= 1440, "运动时长需在 1-1440 分钟之间")
    return rounded(Decimal(str(met)) * Decimal("3.5") * Decimal(str(weight_kg))
                   / Decimal(200) * Decimal(str(minutes)), "0.1")


def training_volume(sets: list[dict]) -> float:
    return rounded(sum((Decimal(str(s.get("weight_kg") or 0)) *
                        Decimal(str(s.get("reps") or 0)) for s in sets if s.get("completed", True)),
                       Decimal(0)), "0.1")
