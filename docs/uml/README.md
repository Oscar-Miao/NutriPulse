# UML 图（PlantUML）

对应《软件工程》大作业纲要要求的三张图：用例图、类图、顺序图（可多张）。源文件为 `.puml` 文本，便于 diff 和评审修改。

| 文件 | 内容 | 状态 |
|---|---|---|
| `usecase.puml` | 用例图：用户 / 管理员 / 系统内 Agent 三类参与者，含"查看今日决策卡"的 include 拆解 | 草稿，按最终范围增删 |
| `class.puml` | 类图：`MealEntry`/`MealItem`/`DecisionCard` 实体、`DecisionRule` 抽象 + 三个规则实现、`DecisionCardService`、`NutritionService`、`DecisionCardRepository`、`ModelProvider`/`GatewayProvider` | **与代码一致**（2026-12-22 核对） |
| `sequence_decision_card.puml` | 顺序图：今日决策卡闭环（真实调用链） | 与 `app/application/agent/decision_card.py` 一致 |
| `sequence_meal_plan.puml` | 顺序图：AI 饮食顾问多智能体编排 + 降级 | 目标设计，Agent 模块落地后校对 |

## 渲染

- VS Code 安装 PlantUML 插件后直接预览；
- 或安装 `plantuml` + Java 后执行：`plantuml -tpng docs/uml/*.puml`（需要 Graphviz 时改用 `-tsvg`）。

## 图 ↔ 代码对照

| 图中的类 | 代码位置 |
|---|---|
| `MealItem` / `MealEntry` / `DecisionCard` | `server/app/domain/entities.py` |
| `DecisionRule` / `BudgetRule` / `ProteinRule` / `RepeatRule` | `server/app/application/agent/decision_rules.py` |
| `DecisionCardService` | `server/app/application/agent/decision_card.py` |
| `NutritionService` | `server/app/application/nutrition/nutrition_service.py` |
| `DecisionCardRepository` | `server/app/infrastructure/db/decision_card_repository.py` |
| `ModelProvider` / `GatewayProvider` | `server/app/infrastructure/agent/provider.py` |
| `Handler` | `server/app/api/http.py`（模块级 `decision_cards = DecisionCardService()`） |

## 维护约定

- 代码改动涉及类/接口/调用链时同步改 `.puml`，并在报告第 5 章注明"图与代码一致"。
- 决策卡的实现说明见 `docs/决策卡说明.md`，OO 设计说明见 `docs/OO建模说明.md`。
