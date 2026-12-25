# UML 图与代码对照表（2026-12-24 全量核对）

对应《软件工程》大作业纲要第 5、7、16 章要求的三类 UML 2.x 图（用例图、类图、顺序图），全部与当前仓库代码 100% 对应。

| 文件 | 内容 | 状态 |
| :--- | :--- | :--- |
| `usecase.puml` | 用例图：用户 / 管理员 / 多智能体系统 / 外部传感器与天气源 | **已定稿（与 v2.0 一致）** |
| `class.puml` | 类图：领域实体、三层记忆、三角色多智能体编排、R1–R5 策略规则、业务 Service 门面、OpenAI+缓存装饰器、Flutter 跨平台端口 | **与代码 100% 一致** |
| `sequence_decision_card.puml` | 顺序图：1 秒状态打卡 / 传感器 → 三层记忆 → R1–R5 弹性调度决策卡 → 安全审计 → 执行与回读验证 | **已落地实现** |
| `sequence_meal_plan.puml` | 顺序图：AI 饮食顾问三角色多智能体编排（Perception → Planner ↔ SafetyCritic ≤3 轮）+ 缓存 + 规则降级 | **已落地实现** |

## 图 ↔ 代码逐项核对表

| UML 类 / 接口 | 代码文件位置 |
| :--- | :--- |
| `MealItem` / `MealEntry` / `DecisionCard` | `server/app/domain/entities.py` |
| `MemoryManager` / `AgentContext` / `DailyCheckinRepository` / `EpisodicMemoryStore` | `server/app/agent/memory.py` |
| `AgentRole` / `PerceptionAgent` / `PlannerAgent` / `SafetyCriticAgent` / `AgentOrchestrator` | `server/app/agent/orchestrator.py` |
| `AgentTrace` / `TraceStep` / `TraceRepository` | `server/app/agent/trace.py` |
| `DecisionRule` / `ElasticRecoveryRule(R4)` / `BudgetRule(R1)` / `ProteinRule(R2)` / `RepeatRule(R3)` / `MicroActivationRule(R5)` | `server/app/application/agent/decision_rules.py` |
| `DecisionCardService` | `server/app/application/agent/decision_card.py` |
| `NutritionService` / `FitnessService` / `RecommendationService` / `AnalyticsService` | `server/app/application/{nutrition,fitness,recommendation,analytics}/*_service.py` |
| `AuthService` / `QuotaService` | `server/app/application/auth/service.py` |
| `ModelProvider` / `GatewayProvider` | `server/app/infrastructure/agent/provider.py` |
| `OpenAICompatibleProvider` / `CachedModelProvider` / `PromptRegistry` / `CacheRepository` | `server/app/infrastructure/llm/` |
| `WeatherClient` / `WeatherSnapshot` | `server/app/infrastructure/context/weather.py` |
| `ServerConfig` / `load_dotenv` | `server/app/config.py` |
| `DecisionCardRepository` | `server/app/infrastructure/db/decision_card_repository.py` |
| `HardwareSensorPort` / `PedometerSensorAdapter` / `PhoneSensorSyncService` / `NativeDevice` | `client/lib/core/device_ports.dart`, `client/lib/core/native_device.dart` |
