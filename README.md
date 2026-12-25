# NutriPulse v2.0 · 反断签弹性健康管理与多智能体系统

**NutriPulse** 是一款采用纯面向对象分层架构开发的饮食、健身与弹性生活调度软件（Flutter 跨平台客户端 + Python/SQLite 云端服务 + 三角色多智能体引擎）。

核心差异化理念：**拒绝“旧仪表盘 + 套壳聊天框”**，通过 **三层记忆架构 + 手机真实硬件传感器/天气/1 秒状态感知 + R1–R5 弹性止损规则 + 三角色确定性安全仲裁（Perception → Planner ↔ SafetyCritic）**，把健康管理做成低摩擦的“弹性生活调度决策卡”。

---

## 一、一键启动（Docker Compose）

### 1. 本地评测 / 答辩一键启动（零外部依赖）
```bash
docker compose -f docker-compose.local.yml up --build
```
启动后访问健康检查：`http://127.0.0.1:8787/api/v1/health`（默认演示令牌 `nutripulse-local-demo-token-2026`，内置中文字体支持 PDF 导出，SQLite 数据持久化在 Docker Volume）。

### 2. 云端 / Cloudflare Tunnel 部署（推荐生产/真机演示）
1. 复制配置模板并填入 OpenAI 兼容大模型 Key、≥ 24 位随机 `NUTRIPULSE_API_TOKEN` 以及管理员初始账号密码：
   ```bash
   cp .env.example .env
   ```
2. 启动并自动接入已有 `cloudflared` 所在的 `netkeeper_default` 网络：
   ```bash
   docker compose up -d --build
   ```
3. 验证公网 HTTPS 接口：`https://<your-public-domain>/api/v1/health`。
4. **多用户注册审批与 Web 管理员控制台**：
   - 访问 `https://<your-public-domain>/admin`（或客户端 `我的 → 管理员控制台`），使用 `.env` 中配置的管理员账号（默认 `admin` / `admin123456`，生产环境请及时修改）登录。
   - 新用户在 App 注册后默认为 `PENDING`（待审批）状态，需管理员批准后方可登录；每名用户享有完全隔离的数据空间和独立的每日真实 AI 调用额度（`NUTRIPULSE_DEFAULT_DAILY_AI_QUOTA`，默认 20 次/天，SQLite 缓存命中免费不扣额度）。

---

## 二、客户端运行与构建（Android / Web / iOS）

```bash
cd client
flutter pub get
flutter analyze                 # 静态分析（0 问题）
flutter test                    # 187 项单元与组件测试
flutter build apk --debug       # 构建 Android APK（内置 Health Connect + 硬件计步传感器）
flutter build web               # 构建 Web 调试/展示端
```

- **Android 真机/模拟器**：已接入 `HealthConnectAdapter`（步数/活动热量/心率/体重/体脂）与 `pedometer` 硬件计步传感器（`TYPE_STEP_COUNTER`）。
- **iOS 真机（支持免费 Apple 开发者账号）**：在 macOS 上执行 `flutter create --platforms=ios .` 并配置 `NSMotionUsageDescription`，通过 `CoreMotion.CMPedometer` 采集真实步数（自动优雅降级跳过需付费证书的 HealthKit）。
- **Web 调试端**：支持 URL 参数快速连云端，如 `?api=https://your-domain&token=your-token`。

---

## 三、核心架构与目录导览（面向团队协作与答辩）

```text
NutriPulse/
├─ Dockerfile / docker-compose.yml / docker-compose.local.yml  # 一键容器化部署
├─ .env.example                                                # OpenAI 兼容 LLM 与云端配置模板
├─ server/
│  ├─ app/config.py                 # ServerConfig (local/cloud) + .env 加载
│  ├─ app/api/http.py               # REST API / CORS / SSE / 多用户鉴权与管理路由
│  ├─ app/api/admin_web.py          # Web 管理员控制台（GET /admin）
│  ├─ app/application/auth/         # AuthService（注册审批/会话）+ QuotaService（每日 AI 额度）
│  ├─ app/agent/                    # 【智能体核心包】
│  │  ├─ memory.py                  #   三层记忆（Working / Constraints / Episodic）
│  │  ├─ orchestrator.py            #   三角色协作（Perception / Planner / SafetyCritic ≤3轮）
│  │  └─ trace.py                   #   执行轨迹持久化与可观测指标
│  ├─ app/infrastructure/llm/       # 【大模型基础设施】
│  │  ├─ openai_provider.py         #   OpenAI 兼容适配器（文本 + VLM 识餐）
│  │  ├─ cache.py                   #   SQLite 缓存装饰器（CachedModelProvider）
│  │  └─ prompts.py                 #   Prompt 模板与鲁棒 JSON 提取
│  ├─ app/infrastructure/context/   # Open-Meteo 实时天气感知客户端
│  ├─ app/application/              # 业务 Service 门面与 R1-R5 决策卡服务
│  ├─ app/domain/                   # 不可变领域实体（DecisionCard / MealEntry / 能量代谢模型）
│  ├─ migrations/                   # 001–047 SQLite 增量迁移（含多用户与 AI 额度表）
│  ├─ tests/                        # 490+ 后端单元与 HTTP 黑盒测试
│  └─ tools/eval_agent.py           # 智能体定量准确率 / 安全拦截率 / 缓存加速评测脚本
├─ client/
│  ├─ lib/core/api.dart             # 跨平台 HTTP/SSE 客户端（零 dart:io 依赖）
│  ├─ lib/core/device_ports.dart    # Ports & Adapters（HardwareSensorPort + PhoneSensorSyncService）
│  ├─ lib/features/auth/            # 多用户登录 / 注册审批申请页
│  ├─ lib/features/diet/            # 1 秒状态感知条、R1-R5 弹性决策卡与轨迹折叠面板
│  └─ lib/features/profile/         # 账号额度卡片、App 内管理员控制台、长期记忆与 Agent 指标看板
└─ docs/
   ├─ uml/                          # 用例图 / 类图 / 双顺序图（PlantUML）及代码对照表
   ├─ OO建模说明.md                  # OO 设计原则与代码证据
   └─ 智能体性能评测报告.md          # 定量评测结果（可直接用于报告第 11 & 16.6 章）
```

---

## 四、测试与定量评测命令

```bash
# 后端全量测试
cd server
python -m unittest discover -s tests

# 运行智能体定量评测并生成 Markdown 报告（加 --live 额外实测真实 LLM 冷/热缓存加速比）
python tools/eval_agent.py --live --write-doc
```
