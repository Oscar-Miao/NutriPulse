"""The supported dietary vocabulary and explicit constraints for the demo catalogue."""
ALLERGENS = {'peanut': '花生', 'egg': '鸡蛋', 'milk': '牛奶/乳制品', 'soy': '大豆',
             'fish': '鱼类', 'shellfish': '虾蟹/贝类', 'tree_nut': '树坚果', 'wheat': '小麦', 'sesame': '芝麻'}
ALLERGEN_ALIASES = {
    **{key: key for key in ALLERGENS}, '花生': 'peanut', '鸡蛋': 'egg', '蛋类': 'egg',
    '牛奶': 'milk', '乳制品': 'milk', '奶类': 'milk', '大豆': 'soy', '黄豆': 'soy', '豆制品': 'soy',
    '鱼': 'fish', '鱼类': 'fish', '虾蟹': 'shellfish', '甲壳类': 'shellfish', '贝类': 'shellfish',
    '坚果': 'tree_nut', '树坚果': 'tree_nut', '小麦': 'wheat', '芝麻': 'sesame',
}
SEVERITIES = {'unknown': '未分级/不确定', 'mild': '轻度（自报）',
              'moderate': '中度（自报）', 'severe': '重度（自报）'}
CUISINES = {'chinese_home': '中式家常', 'light_meal': '轻食简餐', 'western': '西式简餐', 'japanese': '日式'}
SPICE_LEVELS = {'none': '不辣', 'mild': '微辣', 'medium': '中辣', 'hot': '重辣'}
SCENARIOS = {'self_cook': '自己下厨', 'takeout': '外卖', 'dine_in': '堂食', 'convenience': '便利店'}
FLAVORS = ('清淡', '咸鲜', '甜口', '香辣')
RESTRICTIONS = {'vegetarian': '蛋奶素（不含肉和鱼）', 'vegan': '纯素',
                'no_pork': '不吃猪肉', 'no_beef': '不吃牛肉', 'no_alcohol': '不含酒精',
                'halal': '清真认证要求', 'kosher': '洁食认证要求', 'gluten_free': '无麸质要求（需核实）'}
RESTRICTION_ALIASES = {**{key: key for key in RESTRICTIONS},
    '素食': 'vegetarian', '蛋奶素': 'vegetarian', '纯素': 'vegan', '纯素食': 'vegan',
    '不吃猪肉': 'no_pork', '不吃牛肉': 'no_beef', '不含酒精': 'no_alcohol',
    '清真': 'halal', '犹太洁食': 'kosher', '洁食': 'kosher',
    '无麸质': 'gluten_free', '无麸质饮食': 'gluten_free', '麸质': 'gluten_free'}

# These sets describe only the twelve known, single-ingredient demo foods.
# Unknown catalogue additions require an explicit classification before they
# can satisfy a dietary pattern. Allergen verification alone does not prove it.
_PLANTS = {'oats', 'rice', 'broccoli', 'tofu', 'banana', 'sweet_potato', 'peanut'}
_KNOWN = _PLANTS | {'egg', 'chicken', 'salmon', 'yogurt', 'beef'}
ALLOWED_FOODS = {'vegetarian': _PLANTS | {'egg', 'yogurt'}, 'vegan': _PLANTS,
                 'no_pork': _KNOWN, 'no_beef': _KNOWN - {'beef'}, 'no_alcohol': _KNOWN,
                 # The demo has no certification or preparation-chain evidence.
                 'halal': set(), 'kosher': set(), 'gluten_free': set()}


def violates_pattern(food_ids: set[str], restrictions: set[str]) -> bool:
    return any(not food_ids <= ALLOWED_FOODS[key] for key in restrictions & ALLOWED_FOODS.keys())
