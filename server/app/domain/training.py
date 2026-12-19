"""Explicit demo-plan metadata and literal exercise preferences, not medical advice."""
import re

TRAINING_GOALS = {'maintenance': '一般体能/维持', 'fat_loss': '减脂体能', 'muscle_gain': '增肌',
                  'strength': '力量提升', 'recovery': '停训后回归'}
EQUIPMENT = ('哑铃', '杠铃', '训练凳', '深蹲架', '滑轮/拉力器', '固定力量器械', '弹力带', '引体架', '台阶/训练箱')
PLAN_REQUIREMENTS = {
    'PLAN-01': ('maintenance', 'beginner', ['哑铃', '训练凳', '滑轮/拉力器', '固定力量器械', '台阶/训练箱']),
    'PLAN-02': ('fat_loss', 'beginner', ['杠铃', '深蹲架', '训练凳', '滑轮/拉力器']),
    'PLAN-03': ('muscle_gain', 'intermediate', ['杠铃', '深蹲架', '哑铃', '训练凳', '滑轮/拉力器', '固定力量器械']),
    'PLAN-04': ('muscle_gain', 'intermediate', ['杠铃', '深蹲架', '哑铃', '训练凳', '滑轮/拉力器', '固定力量器械', '引体架']),
    'PLAN-05': ('strength', 'advanced', ['杠铃', '深蹲架', '训练凳', '哑铃', '固定力量器械', '滑轮/拉力器']),
    'PLAN-06': ('recovery', 'recovery', ['弹力带', '台阶/训练箱']),
}


def exercise_name(prescription: str) -> str:
    strength = re.match(r'^(.*?)\s+\d+[×xX]\d+(?:[-–]\d+)?.*$', prescription)
    if strength:
        return strength.group(1).strip()
    timed = re.match(r'^(.*?)\s+\d+(?:[-–]\d+)?\s*(?:分钟|秒).*$', prescription)
    return timed.group(1).strip() if timed else prescription
