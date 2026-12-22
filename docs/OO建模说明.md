# OO 建模说明（交付物与代码对照）

日期：2026-12-22。对应完善方案 §3「OO 重构」与报告第 5、7 章。本次先以**决策卡模块**做完整 OO 示范：实体、抽象规则、服务、仓储、适配器全部到位，且类图/顺序图与代码逐项对应；其余业务模块保留原有实现，经 `NutritionService` 门面接入，后续按 §3.3 三步渐进重构。

## 一、交付物

| 交付物 | 位置 |
|---|---|
| 用例图 | `docs/uml/usecase.puml` |
| 类图（与代码一致） | `docs/uml/class.puml` |
| 顺序图：决策卡闭环（已实现） | `docs/uml/sequence_decision_card.puml` |
| 顺序图：多智能体餐单编排（目标） | `docs/uml/sequence_meal_plan.puml` |
| 图↔代码对照表 | `docs/uml/README.md` |

## 二、面向对象原则落地（每条都有代码证据）

| 原则 | 落地方式 | 代码 |
|---|---|---|
| **封装** | 状态只能通过方法改变：`DecisionCard` 不可变，状态迁移返回新对象；外部不直接改表 | `domain/entities.py`：`accepted()` / `closed()` / `allows_recipe()`；`DecisionCardRepository` 封装 SQL |
| **抽象与多态** | `DecisionRule` 抽象类定义 `rule_id / priority / evaluate`；三个规则类各自实现；`evaluate()` 只依赖抽象 | `application/agent/decision_rules.py`；测试 `test_rules_are_polymorphic` 验证可注入自定义规则 |
| **开闭原则** | 新增规则只需新增 `DecisionRule` 子类并加入 `RULES`，`DecisionCardService` 不改 | 同上 |
| **依赖倒置** | 服务依赖 `NutritionService`、`DecisionCardRepository` 抽象接口；模型调用依赖 `ModelProvider` 抽象 | `decision_card.py` 构造函数注入；`infrastructure/agent/provider.py` |
| **单一职责** | 规则只做条件判断与文案；服务编排"感知→决策→执行→回读"；仓储只做持久化；实体只表达领域规则 | 四个文件职责分离 |
| **可测试性** | 依赖全部可替换：测试用 `SpyRepository` / `SpyNutrition` 继承真实类计数，证明注入生效 | `tests/test_decision_cards.py::test_service_supports_dependency_injection` |
| **接口隔离** | `ModelProvider` 只有 `configured / invoke` 两个方法；`NutritionService` 只暴露决策卡需要的 4 个用例 | 同上 |

## 三、一次闭环里的对象协作

```
App → Handler._route → DecisionCardService.today_card(trigger)
        ├─ profile_provider()            → 校验适用范围 / 饮食限制
        ├─ summary_provider(day)         → 账本 / 预算 / 训练
        ├─ repository.pending_for()      → 已有待处理卡直接返回
        ├─ repository.rule_ids_for()     → 当天已展示规则（防打扰）
        ├─ _context()                    → 计划餐(MealEntry 实体) + 近7天 + 安全候选
        ├─ for rule in self.rules: rule.evaluate(ctx)   ← 多态
        └─ repository.add(DecisionCard)
App → Handler → DecisionCardService.accept(card_id, body)
        ├─ repository.get()              → DecisionCard 实体
        ├─ card.allows_recipe(recipe_id) → 只允许本卡候选
        ├─ nutrition.delete_meal() / _plan_from_recipe() → 改计划
        ├─ summary_provider(day)         → 回读验证
        └─ repository.update(card.accepted(applied_ref, now))
```

## 四、覆盖范围与后续

- **已 OO 化**：决策卡全链路（实体 → 规则 → 服务 → 仓储 → 适配器）。
- **门面接入**：`nutrition` 模块仍为模块级函数，经 `NutritionService` 暴露给决策卡；`fitness`、`analytics`、`recommendation` 尚未建服务类。
- **后续（§3.3）**：把 `MealEntry` / `Recipe` / `NutritionTarget` 实体推进到记账与推荐主链路；为 `recommendation`、`fitness` 建服务类与仓储接口；完成后同步更新 `class.puml` 并把 `NutritionService` 门面替换为真实用例类。

## 五、维护规则

1. 类图里的每个类/方法必须能在代码里找到（`docs/uml/README.md` 有对照表）。
2. 改接口、加类、改调用链时同步改 `.puml`，否则报告第 5 章的"图与代码一致"不成立。
3. 新增规则/适配器时优先写新类而不是改 `if/else`；需要新依赖时走构造函数注入。
