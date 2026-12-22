# NutriPulse 本地服务

Python 3.11+；运行前执行 `python -m pip install -r requirements.txt`。Pillow 用于识餐图片解码与重新编码，ReportLab 用于中文 PDF 导出。运行 `python run.py` 后，健康检查为 `GET /api/v1/health`，普通业务接口统一返回 `{ "data": ..., "request_id": "..." }`；错误返回 `code/message/request_id/retryable`。

当前配套迁移至 `042`：身体同步的原始值、来源/派生修订、删除、游标与回执在同一事务提交；支持固定请求去重、明确重读及授权/隐私代次隔离。完整后端 466 项、Flutter 182 项、真实 Dart HTTP 128 项及 Agent HTTP/SSE 11 项通过，静态分析无问题；Android 合成 SDK 专项 9 项通过。其他设备类型全量/增量及真实平台仍未完成验收。只按原 PRD 推进，107 个编号和待办见 [逐项矩阵](../docs/PRD逐项验收矩阵.md)。详见 [身体同步说明](../docs/身体历史同步与断点续传说明.md)、[测量来源修订](../docs/测量来源修订与当前版本说明.md) 和 [Outbox 恢复](../docs/Outbox交付与恢复说明.md)。

`GET /api/v1/diagnostics/logs?limit=100` 可导出当前进程最近的请求诊断（上限 500 条，需与业务接口相同的 Bearer 令牌）。每条只含时间、请求 ID、HTTP 方法、模块、状态码、耗时、错误码及异常类型；不记录 URL/查询参数、请求正文、授权头、异常原文或健康数据。日志仅驻留内存、重启清空，响应禁止缓存；个人页“连接诊断”可经系统文件选择器保存 JSON。此接口用于本地排障，不代表持久审计或性能 SLA 监控。

局域网模式启动后，电脑终端显示 `XXXX-XXXX-XXXX-XXXX` 配对码。手机调用无须 Bearer 的 `POST /api/v1/auth/pair`，请求 `{"code":"..."}`；成功返回限时 `access_token/token_type/expires_at`，手机只把令牌存入 Android Keystore 保护的存储。配对码有效 10 分钟、仅成功一次、5 次错误后锁定；令牌最多有效 24 小时，服务重启即失效。需要新码时由电脑端使用管理员密钥调用 `POST /api/v1/auth/pair-code`（请求 `{}`），不得把管理员密钥发送给手机。全量清空个人数据后当前服务的配对令牌也会失效。旧版手工管理员令牌仍可使用，但不推荐。配对请求及令牌响应在 HTTP 上仍是明文，**只能用于可信私有网络**；不可信网络须自行配置 HTTPS，不能把这套 Demo 配对视为抗窃听的生产级认证。

## 环境配置

| 变量 | 默认值 | 用途 |
| --- | --- | --- |
| `NUTRIPULSE_DB` | `server/data/nutripulse.sqlite3` | SQLite 文件位置 |
| `NUTRIPULSE_HOST` | `127.0.0.1` | 监听地址；局域网只允许明确的 RFC1918/ULA 私有网卡地址，拒绝 `0.0.0.0` 和公网地址 |
| `NUTRIPULSE_PORT` | `8787` | HTTP 端口 |
| `NUTRIPULSE_API_TOKEN` | 空 | 电脑端管理员 Bearer 密钥；局域网模式必填且至少 24 字符，建议用随机生成器创建，不需复制到手机 |
| `NUTRIPULSE_AGENT_URL` | 空 | 联网 Agent 网关 HTTPS URL（也允许本机回环 HTTP） |
| `NUTRIPULSE_AGENT_TOKEN` | 空 | Agent 网关 Bearer 令牌 |
| `NUTRIPULSE_RECOMMENDATION_WEIGHTS` | 空（使用 PRD 七项默认权重） | 可选 JSON 对象；须包含 `macro/calorie/preference/stage/scenario/diversity/feedback` 七项、每项 0–1 且合计为 1；无效配置回退默认权重并记警告 |
| `NUTRIPULSE_RSS_URL` | 空 | HTTPS RSS 资讯源，后台每 6 小时尝试刷新 |
| `NUTRIPULSE_RSS_ALLOWED_HOSTS` | 空 | 逗号分隔的额外可信域名；默认只信任 RSS 域名，文章和封面跨域时需显式加入 |
| `NUTRIPULSE_REPORT_FONT` | Windows 默认使用 `C:\Windows\Fonts\simhei.ttf` | 导出中文 PDF 的可嵌入 TTF 字体；非 Windows 可手动设置 |
| `NUTRIPULSE_BACKUP_DIR` | 数据库旁的 `backups/` | 自动日/周备份及迁移前备份目录 |

联网网关请求为 `POST` JSON：`{"agent_type":"...","input":{...}}`。响应是业务 JSON 对象。当前类型：

- `food_vision`: `items` 数组，每项含 `name,estimated_grams,kcal,carb_g,protein_g,fat_g,confidence`；可含 `warnings`。
- `meal_recommendation`: `recipe_ids` 数组，只能使用请求 `safe_candidates` 中的 ID；可含 `reasons_by_id`、`modifications_by_id`，值为短字符串数组。
- `food_chat`: `reply` 字符串；可选 `proposal`。推荐结构为 `{meal_type,recipe_id}`，其中 `recipe_id` 必须来自请求 `context.safe_recipes`，服务端会重建食材、营养及估算价格；未设置单餐价格上限时，也接受 `{meal_type,items:[{name,grams,kcal,carb_g,protein_g,fat_g,allergens}]}` 自由方案。设置价格上限后，自由方案因无法核验价格而被拒绝。
- `workout_recovery`: 仅返回 `{ "advice_ids": ["protein", "carb", "water"] }` 这类 ID 列表，且每个 ID 必须来自请求的 `allowed_advice`；服务端不接受 Agent 新增建议文字、食材或剂量。
- `nutrition_diagnosis`: `observations` 为短字符串数组；`advice` 为对象数组，每项需有 `text` 和 1–5 个 `evidence_refs`（`{"period":"YYYY-MM-DD","metric":"net_kcal"}` 等引用输入 `series` 中实际存在的周期及指标）；可选 `confidence`（0–1）与 `model`（网关报告的模型标识）。缺失或伪造依据时整份 Agent 输出回退为本地规则；网关报告的模型名不是客户端独立验证的身份。

Agent 结果始终视为不可信输入：图片识别需用户确认；推荐 Agent 仅解释服务器安全候选，最终采用服务器排序；对话方案在展示时校验数值、热量预算和饮食限制，确认预记入时再按最新账本、偏好和菜谱复核。已登记菜谱的食材与营养由服务端计算，模型填写的明细不会直接采用；若价格上限已配置，只有价格可核算且符合上限的菜谱可入账。有过敏或忌口配置时，未知食材会被拒绝；内置食材目录也无法验证餐厅真实配料或交叉接触，用户仍须核对。

识餐请求的 Base64 原图仅在内存中处理：服务端校验声明格式与真实解码格式一致、文件可完整解码、单帧及最多 800 万像素，再按方向信息旋转、最长边缩至 1600 像素并重新编码为无 EXIF 的 JPEG；只有重新编码的内容进入 Agent 网关。输入限制 1 KB–3.5 MB，输出也不超过 3.5 MB。无法解码、超尺寸或 MIME 不符时返回 400，且不建立识餐任务。客户端仍会先压缩和清除 EXIF；服务端重复校验是独立安全边界。图片像素和元数据不会写入服务端数据库，审计只保存哈希与结构化结果。

资讯抓取只接受 HTTPS 域名，拒绝跳转至白名单之外的地址、IP 字面量和不安全文章链接。抓取失败保留数据库中已有资讯；客户端仅缓存最近一次成功读取的公开资讯字段，并注明缓存时间。若 RSS 的文章或图片托管于另一域名，先审核该域名，再配置 `NUTRIPULSE_RSS_ALLOWED_HOSTS`。

文章默认可见、优先级为 0。持有 API 令牌的本机管理员可调用 `PATCH /api/v1/articles/{id}/moderation`，请求体为 `{"status":"VISIBLE"|"HIDDEN","priority":0..100}`；首页先按优先级、再按发布时间排序，最多显示 10 条。隐藏文章不会返回给客户端，但已离线缓存的旧文章只能在客户端下一次成功同步后更新。

## 关键接口

Flutter 的识餐和对话使用可取消的任务接口（迁移 `021_agent_tasks.sql`）：

- `POST /agent/tasks`，需 `Idempotency-Key`。识餐请求为 `{"kind":"food_vision","scan_operation_key":"照片重试键","payload":{"image_base64":"...","mime_type":"image/jpeg"}}`；对话请求为 `{"kind":"food_chat","chat_id":"...","payload":{"content":"..."}}`。返回 202 和任务状态，不等待模型结果。
- `GET /agent/tasks/{id}` 查询完整状态；`GET /agent/tasks/{id}/events` 返回 `text/event-stream`，事件为 `state/result/error`，每个 `data` 是带 `id/status/result/error_code/error_message` 的任务快照。首次连接会返回当前状态；不自动重发模型请求。所有接口沿用 Bearer 权限和 `Cache-Control: no-store`。
- `POST /agent/tasks/{id}/cancel` 取消任务并关闭本地上游连接。若业务提交已完成，返回 `SUCCEEDED`；若取消先完成，任务与识餐均不可继续提交。任务总时限 60 秒，排队计入时限。事件流观察者断开后，服务会在下一次发送时取消任务，心跳检查间隔 5 秒。
- 同一请求键不能使用不同内容；同一对话或照片操作最多一条活跃任务。失败后由用户发起新请求键的明确重试；照片仍使用原照片重试键，防止重复识餐任务及重复入账。
- 任务表不保存原始照片或待生成提示词。进程重启后不能凭空恢复这些内存输入，未完成任务转 `FAILED/SERVER_RESTARTED`；客户端可用本机照片草稿重试。已成功对话仍在会话历史，重新打开会话可接续仍活跃的任务。
- 个人分类清空会取消在途任务并删除任务结果，迟到结果不能重新写回。网关目前仍按完整 JSON 协议返回结果，事件流不代表供应商逐 token 输出；断开连接也不保证供应商停止计算或计费。

更新 APK 后应重启本地服务，以加载新任务接口。迁移前会自动备份；回滚应停服，先导出升级后新增记录，再将迁移前备份恢复到新数据库路径。

| 分类 | 接口 |
| --- | --- |
| 档案 | `GET/PUT /profile`，`GET/POST /profile/avatar`，`GET/POST /measurements`，`POST /measurements/preview`，`POST /goals/preview`，`POST /goals`，`POST /metabolism/preview`，`PUT /metabolism`，`GET/POST /metabolism/calibrations`，`POST /metabolism/calibrations/preview`，`GET /metabolism/calibrations/{id}`，`GET /preferences/catalog`，`POST /preferences/preview`，`PUT /preferences`，`GET /training-profile/catalog`，`PUT /training-profile` |
| 隐私 | `GET /privacy/export?category=...`，`GET /privacy/delete-preview?category=...`，`POST /privacy/delete` |
| 饮食 | `GET /nutrition/days/{date}`，`GET /foods?q=...`，`GET /foods/frequent`，`POST /meals`，`POST /meals/{id}`（状态），`POST /water-logs`，`POST /food-scans`，`POST /food-scans/{id}/confirm` |
| 健身 | `GET /training-plans`，`POST /training-plans/{id}/enroll`，`GET /training-plans/active?date=...`，`POST /training-plans/active/sessions/{id}/replace`，`GET /workouts/context`，`POST /workouts/estimate`，`POST /workouts`，`GET /workouts/{id}/recovery`，`GET /fitness/days/{date}` |
| 设备 | `GET/POST /devices`，`POST /devices/{id}/samples`，`GET /devices/{id}/body-history?limit=20&cursor=...`，`DELETE /devices/{id}?delete_history=false|true`，`GET /devices/conflicts`，`POST /devices/conflicts/{id}/resolve`；Android 端通过 Health Connect 授权读取后导入，不是手表厂商 OAuth |
| 决策 | `POST /recommendations/meals`，`POST /recommendations/{id}/accept`，`POST /recommendations/{id}/feedback`，`POST /agent/chats`，`POST /agent/chats/{id}/messages`，`POST /agent/chats/{id}/accept` |
| 统计/资讯 | `GET /analytics/energy`，`GET /analytics/macros`，`GET /analytics/habits`，`GET /analytics/body-composition`，`POST/GET /analytics/diagnostics`，`POST /reports`，`GET /articles` |
| 运维/配对 | `GET /health`，`GET /diagnostics/logs?limit=1..500`（鉴权、脱敏、仅当前进程），`POST /auth/pair`，管理员 `POST /auth/pair-code` |

路径均以 `/api/v1` 为前缀。手工餐食、运动、饮水新增、拍照识餐和训练计划启用请求支持 `Idempotency-Key`：同一次保存的超时重试必须复用原键及原内容，成功后新建记录才使用新键；客户端表单在结果未明时不允许修改内容后复用旧键。推荐接受、对话方案接受和识餐确认按服务端业务对象保证并发/重试仅入账一次，不依赖客户端每次请求的随机键。计划餐不会计入真实摄入，确认吃过后才计入。

`GET /analytics/habits?start=YYYY-MM-DD&end=YYYY-MM-DD` 给出所选周期的饮水覆盖与目标达标日、已知膳食纤维克数和未知项数量、早午晚三餐记账覆盖，以及官方计划跟练完成数。纤维只汇总明确填报的已吃餐食，未填值不当作 0；计划餐不参与摄入。饮水达标只比较已经结束且确实记水、又有当日目标的日期；三餐与训练比例只用已结束日，分别至少有 3 个有效样本才提供百分比。今天的已记数据可见，但不纳入上述完成率。旧停练报名缺少实际停练日期时，对应排程保守排除并返回 `legacy_stop_unknown_sessions`，不把潜在停练后的日程当作失败。迁移 `020_plan_stop_date.sql` 为新停练或切换计划写入 `stopped_on`；历史日期不作猜测回填。PDF 报告采用同一周期和相同缺失值口径。升级前自动备份；回滚应停服后将迁移前一致快照恢复到新的数据库路径并切换 `NUTRIPULSE_DB`，不要直接删列或覆盖正式库。

`GET /analytics/body-composition?start=YYYY-MM-DD&end=YYYY-MM-DD` 逐周返回 `weight_kg`、`body_fat_pct` 与 `training_volume_kg`。同周多次测量分别取最新体重和最新非空体脂；无测量的周返回 `null` 而非沿用旧值。Android 把体重放在独立 kg 图中，避免和体脂百分比、训练容量共用坐标。PDF 报告版本 `analytics-pdf-v3` 的趋势表加入体重列。

推荐与对话方案已经入账后，重复确认返回同一餐食 ID 和账本中的**当前**状态（可能已从 `PLANNED` 变为 `CONSUMED`），不会再生成餐食。若该餐食已删除，重复确认返回 HTTP 409 `ALREADY_REMOVED`，需重新推荐或发起新对话；不会返回失效 ID。重复 `DELETE /meals/{id}` 成功且不再写第二条删除审计事件；原有 5 秒撤销窗口仍从第一次删除计时。

`GET /workouts/{id}/recovery` 读取已保存的训练组容量、时长、估算热量与对应日期的最新饮食/饮水账本，返回 `summary/evidence/advice/notices/source/reference`；无目标时缺口为 `null`，宏量不完整、历史回顾和估算热量均有边界提示。Android 在训练保存成功后立即请求并展示，获取建议失败也不回滚训练。未配置 Agent 时使用本地规则；配置 Agent 后也只允许从服务端给出的建议 ID 中选 1–3 项，无效响应回退规则，不将模型自造剂量或菜品展示为事实。规则参考面向健康运动成人的 [ISSN 2017 营养时机立场文件](https://pmc.ncbi.nlm.nih.gov/articles/PMC5596471/)；本 Demo 不根据单次运动估算自动增加饮食预算，也不提供诊断、治疗或个体化医学建议。此接口不新增迁移，回退时使用旧版本服务即可；真实 Agent 网关和真机弹窗尚待验收。

目标切换先调用只读的 `POST /goals/preview`，请求体为 `{"goal_type":"muscle_gain"}`；响应含当前/拟议 kcal 与宏量、计算输入、缺失字段和 `input_fingerprint`。确认时把该指纹原样传给 `POST /goals`，若档案、测量、现行目标或日期在此期间改变，服务端返回 409 并要求重新预览。未确认前原目标保持生效。新生成的营养目标保存输入快照、所用测量/目标 ID、档案版本和算法版本；旧目标的输入快照不可倒推，明确保留为空。迁移 `014_target_provenance.sql` 增加这些列，升级前自动备份。

`GET /recipes/{id}` 返回标准份的食材克数、步骤、估算价格，以及由食材营养值汇总的 `nutrition_per_serving`（`kcal/carb_g/protein_g/fat_g/fiber_g`）。客户端选择 0.5/1/1.5/2 份时按相同倍数展示食材、营养与价格；未知价格明确标为未知，不当作免费。数值为静态食材估算，并非餐厅实际成分；预记入时服务端仍重查最新饮食限制与当日预算。

`POST /recommendations/{id}/feedback` 接受 `{"feedback_type":"DISLIKE"|"REPEATED"|"UNSUITABLE"|"CLEAR"}`。每道菜只保留当前反馈，后续推荐按类型降权；反馈不删除安全候选，更不会自动改写过敏原或永久忌口。旧推荐会话的分数与顺序不回写。`POST /recommendations/meals` 带 `{"shuffle":true}` 时，先按同样的过敏、忌口、价格、时间和热量硬约束得到安全池，再只抽出一项；可用 `avoid_recipe_id` 请求“换一个”，有其他候选时不重复上一项。会话快照的 `blind_box` 保存候选清单、候选池指纹、抽中 ID 和时间。迁移 `016_recommendation_feedback.sql` 增加反馈表；反馈归属个人 Agent 数据，可分类导出与清空。升级前自动备份；如需回滚，停服后将迁移前一致备份恢复到新库路径并切换 `NUTRIPULSE_DB`，不要在运行中直接撤销表。

菜品排序在硬约束过滤后按 PRD 七项权重计算，当前版本为 `recommend-v4-preferences-<配置指纹>`。营养缺口 0.35、热量 0.20、偏好 0.15、阶段 0.10、场景 0.10、多样性 0.05、历史反馈 0.05；无偏好按中立 50 分。固定场景先筛选再记场景分 100，显式 `any` 跨场景时采用多项场景权重；菜系、辣度、食材和逐项口味权重影响偏好分。负反馈沿用降低展示优先级的规则。新推荐冻结实际权重、匹配明细、分项、目录标签/来源与排序版本；旧推荐不从当前目录补依据。Agent 解释不能覆盖规则顺序。分数用于 Demo 决策辅助，不代表医学适合度。详细公式见下文 `033` 说明。

`GET /recipes/{id}` 对自煮菜谱额外返回 `substitutions`：仅从迁移 `017_food_substitutions.sql` 的人工维护关系中选取已核验、未触犯当前过敏/忌口的食材；替代克数按原食材热量近似等值计算，并返回替换后全餐每标准份的营养预览。`matches_current_restrictions=false` 表示原菜谱与最新档案冲突，应重新生成推荐。替换只是备餐参考，**不自动改写**推荐项或 `POST /recommendations/{id}/accept` 的计划餐；用户实际替换后须在饮食页修改明细并核对真实包装、过敏原、价格和烹饪方式。恢复旧版本时需停服，使用迁移前一致快照恢复到新库路径并切换 `NUTRIPULSE_DB`；不要直接删除替换表或覆盖正式库。

餐食的热量必填，碳水/蛋白质/脂肪/纤维可缺省。迁移 `015_nutrient_known_mask.sql` 为 `meal_items` 增加逐项已知位（1/2/4/8）；显式填写的 `0` 视为已知，未填写项仅为汇总计算存数值 `0`，同时保留未知标记。`GET /meals` 和常用食物接口返回该标记，整条餐食往返更新时也可原样提交以保留标记。日报返回 `incomplete_macro_items`，周期宏量报表返回 `incomplete_items`；占比只反映已知克数，不应解读为完整摄入。旧版记录无法可靠辨别零与缺失，升级后默认标记为未知，不倒推；升级前自动备份，回滚需停服恢复迁移前一致快照到新库路径。

`GET /training-plans` 默认返回全部六套已发布计划；可用 `level=beginner|intermediate|advanced` 与 `goal_type=fat_loss|maintenance|muscle_gain|recovery` 独立或组合筛选。非法筛选值返回 400，组合无匹配时返回空列表，不擅自放宽条件。Android 健身页默认展示全部计划，点击“只看适合我的”后使用个人页的训练水平和当前目标调用服务端筛选；个人训练水平为 `recovery` 时按初级训练水平筛选并在界面说明。当前跟练计划不受浏览筛选影响。

官方计划目录现为 v2，包含适用人群、风险提示、热身/冷身、进阶规则、替代动作、预计时长、完成标准和更完整的每日动作组次；PLAN-05 的 9 周模板区分积累、强化、减量与技术测试。迁移 `018_plan_catalog_details.sql` 增加计划说明字段和旧模板归档表，随后启动种子更新仅升级版本小于 2 的官方模板。已报名用户的 `plan_version` 和已生成的 `plan_session_instances.template_json` 是历史快照，不会被目录升级覆盖；更早期尚无实例的旧报名可按归档模板补建日程。重新报名才采用新版。迁移前自动备份；如需回滚，停服后恢复迁移前一致备份到新库路径并切换 `NUTRIPULSE_DB`，不要直接删列或覆盖正式库。

力量组支持二选一的 `reps` 或 `duration_sec`：计时组提交 `{"reps":0,"duration_sec":20}`，完成组必须有正数次数或秒数，不能同时提交两种非零目标。时长使用既有 `exercise_sets.duration_sec` 列，不需要新增迁移；计时组可记录外部负重但不计入 `重量×次数` 训练容量。官方计划中的“秒”动作按实记秒数判定完整/部分完成，不再把秒数冒充次数；历史旧记录保留原数据，不倒推时长。

设备活动热量若含有效 `start_at/end_at`，服务端按用户时区的自然日做时间窗结算；重叠时段默认设备优先，未重叠的手工训练仍可计入。已证明的设备—手工重叠进入 `GET /devices/conflicts` 队列，`POST /devices/conflicts/{id}/resolve` 可提交 `KEEP_DEVICE`（整笔手工训练热量不计）、`KEEP_MANUAL`（重叠时段用手工热量）或 `MERGE_NON_OVERLAPPING`（重叠用设备，手工仅计未重叠段）。训练容量和时长始终保留。处置后该日统计缓存立即失效；改动设备样本时间窗会使旧处置失效。旧版仅有每日合计的样本缺少可判定时间窗，继续按设备/手工日合计取较大值，日报 `activity_quality=daily_fallback`，不会虚构冲突。`activity_quality=time_window` 才表示区间结算。跨日活动样本需按用户时区拆分；跨日手工训练目前需分日录入。多设备提供商仍先按单日活动热量选择一处来源，不把多源总量相加。迁移 `013_activity_conflicts.sql` 增加冲突索引、重叠秒数和设备样本激活状态；升级前自动备份，回滚需停服后恢复迁移前备份到新库路径。

`GET /devices` 附带各连接的 `sample_count`。`DELETE /devices/{id}` 默认仅撤销服务端连接并保留原始样本；不能再导入，但该连接既有的活动热量、步数、心率、冲突处置和身体测量继续参与历史统计与目标计算。重新授权同一来源时会复用该连接和样本 ID，避免近 7 天数据重复入账。传入 `delete_history=true` 会永久删除该连接的样本、冲突、关联身体测量和由这些测量生成的目标，同时清除旧 AI 诊断并尝试使用剩余测量重算当前目标；若没有可用测量，当前目标为空。该接口可再次调用以清除先前保留的已撤销连接历史，不影响其他连接或手工账本；响应包含删除数量与目标重算状态。旧导出文件和 Health Connect 自身的数据不会随服务端删除而消失。Android 客户端撤销 Health Connect 时另行关闭自动同步并尝试撤回系统健康权限；若系统撤权失败，会提示用户在系统设置中处理。

兼容旧版曾为同一来源建立多个连接的数据库：统计和冲突队列按 `provider + sample_type + external_id` 只选一份有效样本，优先已完成同步的活动样本，再优先当前有效连接与较新连接。原始重复行仍可导出；跨日更正、删除或切换获选副本会使相关日期统计缓存和冲突状态重新计算。迁移 `019_device_external_lookup.sql` 只增加外部样本 ID 查询索引，不改写已有健康记录；启动时先做迁移前一致备份。如需回滚，停服后恢复该备份到新库路径并切换 `NUTRIPULSE_DB`，不要在运行中覆盖原库。

Health Connect 客户端以单条活动能量区间同步，不再只传每日合计；跨午夜记录按区间时长比例分日，最多 500 条/批。批次提供 `sync_batch_id` 与 `stage_active_energy=true`；最后一批附 `activate_active_dates`，服务端在单一事务中激活本批区间样本、停用该日期旧合计及已从 Health Connect 删除的旧区间样本。失败在最终激活前不会把新旧两套活动数据相加；重复提交同一批的外部样本 ID 不重复入账。撤销但保留历史不会改变已归集数据；删除历史时，相关日期与冲突队列重新计算。当前固定使用个人 Demo 的上海时区；未来支持编辑时区时需同步调整客户端分日规则。

识餐上传中的重复请求返回同一任务的 `PROCESSING` 状态，不重复调用 Agent；稍后以同一照片和重试键再次提交可取回结果。Agent 调用失败后同键可重试，服务异常中断而遗留的 `PROCESSING` 任务在 120 秒后可重新认领；旧调用即使迟到也不能覆盖新结果。客户端选择保存照片草稿时会加密保存照片，并保留该次操作键；删除草稿一并删除重试键。相同键用于另一张照片会返回 409。迁移 `011_food_scan_retries.sql` 增加任务的幂等键、输入指纹、尝试标识和开始时间；升级前自动备份，回滚需停服后恢复迁移前备份到新库路径。照片本体仍不在服务端落盘。

`POST /food-scans/{id}/confirm` 可省略 `items`，此时采用待核对的识别项；显式提供 `items` 时只使用用户提交的复核结果。若 `items=[]` 或 `null`，返回 400 且不写餐食，绝不会回退为原始 AI 识别项。手工补充项可以只提供热量，不明的宏量按未知标记；日报和周期统计会提示不完整。

运动录入的预估接口为 `POST /workouts/estimate`，例如 `{"workout_type":"cycling","intensity":"moderate","minutes":30}`；返回 `kcal/met_value/weight_kg/weight_source/calculation_version`，不写入账本。项目支持步行、跑步、骑行、游泳、瑜伽和力量训练，强度可选 `low/moderate/high`，对应服务端 `app/domain/exercise.py` 中的版本化 Demo MET 参考表；统一按 `MET × 3.5 × 体重kg ÷ 200 × 分钟` 计算。当前 `036` 起未录入具有已知测量时刻的体重时，不再暂用 70 kg；MET 估算明确拒绝，用户可改为填写手工热量。`POST /workouts` 用同一计算函数重新结算，保存实际 MET、强度、来源和 `met-demo-v1`；手工填写热量则保存 `MANUAL/manual-v1`。旧记录标记 `legacy-unversioned`，不伪称可追溯。`PUT /training-profile` 可配置每日活动热量目标 `active_kcal_goal`（50–2000，默认 300）；健身日报返回目标、已完成分钟数、力量估算、设备与手工活动值及来源/同步时间，最近心率另带样本来源与采样时间，无样本不虚构实时心率。迁移 `012_fitness_estimation.sql` 加入这些字段；升级前自动备份，回滚需停服后恢复迁移前备份到新库路径。MET 是粗估，训练容量仍单独记录；设备与手工的区间结算及旧数据回退规则见上文。

`POST /workouts` 的力量组允许 `weight_kg: null` 或省略，表示自重动作；次数、完成状态和可选 RPE/RIR 照常保存。自重组的外部负重容量计 0，不把个人体重虚构为器械重量；混合训练只汇总有明确重量且已完成的组。已完成组必须有大于 0 的次数。Android 按组表单将空白重量发为 `null`，用户可继续跟练恢复回归等自重计划。

`POST /analytics/diagnostics` 每次生成新版本，保存所选区间的统计输入快照、SHA-256 指纹、模型/提示词版本、生成时间和建议引用的指标；响应包含报告 `id/version`。`GET /analytics/diagnostics?start=YYYY-MM-DD&end=YYYY-MM-DD` 返回该区间最近 20 个版本（新到旧）。若 Agent 未配置、失败或依据不合法，会生成并保存本地规则版；`confidence=null` 表示无法可靠评估，不得解释为低置信度。迁移 `007_diagnostic_provenance.sql` 增加来源元数据和查询索引；启动前自动备份，回滚需停服后恢复迁移前备份到新库路径。

年/月能量与宏量报表先读取 `daily_energy_snapshots` 日快照；缺失日期才按账本类型做固定次数的区间聚合，再逐日应用与 `GET /analytics/days` 相同的能量公式并写入快照。宏量原值保留在 `macro_json`，能量与训练容量原值保留在 `raw_json`，跨日汇总先求和再舍入。迁移 `008_analytics_range_indexes.sql` 补充饮水索引，`009_energy_snapshot_invalidation.sql` 扩展快照字段，`010_energy_raw_precision.sql` 保存原始精度；数据库触发器在餐食、饮水、训练、设备样本与目标变更时按受影响日期清除缓存，设备连接撤销时清除该用户缓存。事务回滚同时回滚失效操作。回滚迁移需停服并恢复自动生成的迁移前备份到新库路径。

可在 `server/` 执行 `python tools/benchmark_analytics.py --runs 5`；脚本只在系统临时目录生成合成库，不读取正式数据库，并分别报告首次重算与缓存命中。2026-10-03 本机单进程测试：20 万餐食明细、10 万训练组、5 万设备样本时，367 天能量报表冷查询 143.1 ms、5 次热查询 P95 11.6 ms；宏量报表冷查询 84.4 ms、热查询 P95 10.4 ms。10 倍数据量（200 万/100 万/50 万）时，367 天能量报表冷查询 1153.1 ms、3 次热查询 P95 12.9 ms；宏量报表冷查询 991.4 ms、热查询 P95 9.1 ms。少量合成样本不代表并发、弱磁盘、冷启动或不同设备上的正式 SLA；体脂趋势查询尚未使用此快照。

训练计划启用时以请求 `start_date` 为第 1 周第 1 天，每 7 天为一周，将官方 `plan_days` 展开为个人 `plan_session_instances`；未安排动作的日期为休息日。`GET /training-plans/active?date=YYYY-MM-DD` 及 `GET /fitness/days/{date}` 的 `active_plan` 提供 `progress`、`today_session`、`next_session`、`week_sessions`；每次实例含原始及有效动作，有氧实例附 `minimum_duration_minutes`。按组或按时长结束训练时，`POST /workouts` 提交 `plan_session_id`，服务端校验报名仍有效、日期匹配、实例未结束，并原子更新训练记录与进度；同一实例不允许第二笔训练重复计入。力量计划只有各动作的规定组数及每组最低次数均实际完成才标记 `COMPLETED`；提前结束、次数不足或仅按时长记录为 `PARTIAL`。有氧/间歇计划达到模板最短时长才算完整完成；`progress.completed` 和 `progress.partial` 分开展示，不夸大完成率。动作替换接口示例为 `{"index":0,"replacement":"哑铃卧推 4×8","reason":"器械条件调整"}`，只改个人当次实例，保留替换原因和历史；官方计划模板不变。带组数的计划训练若提交了未在有效动作中的名称，会被拒绝并提示先登记替换。迁移 `005_plan_sessions.sql` 增加计划日实例与唯一会话关联；升级前自动创建 `pre-migration` 备份。若需回滚，停服后将 `NUTRIPULSE_DB` 指向该备份恢复的新库路径，再启动旧版本服务；不要在运行中改写现有数据库。

`POST /reports` 请求示例：`{"period":"week","end":"2026-10-03"}`，周期可选 `day/week/month/year`，截止日期为 `YYYY-MM-DD`。响应是 `application/pdf` 二进制文件，不采用普通 JSON 数据包；仍需 Bearer 令牌，并设置 `Cache-Control: no-store`。导出内容与数据页当前筛选周期一致，体脂/容量对照图为与数据页相同的最近 8 周。报告只在内存中生成，服务端不留存副本；用户在 Android 系统文件选择器中确认保存位置。报告使用规则分析，不会为 PDF 额外请求联网 Agent。无有效代谢目标的周期不虚构消耗和净差。生成时若未安装 ReportLab 或没有可嵌入的中文字体，会返回可读的 503 错误。

`GET /foods/frequent` 仅从未删除且已确认食用的餐食明细中按食物 ID/名称聚合，最多返回 10 项；每项包含最近一次实记的份量、单位、可选克数、热量和宏量，以及使用次数。`ml`/`份`/`个` 如无可靠换算，`grams` 保持 `null`，不会假定 1 ml 或 1 份等于 1 g。`GET /analytics/days?date=...` 还返回只读步数及 `steps_source`/`steps_synced_at`；无设备样本时来源与时间为 `null`。Android 饮食页允许查看历史日期，日期选择器可预记到未来 90 天；此限制是 UI 交互范围，服务端日期 API 仍可查询更久以前的合法历史记录。

`PUT /preferences` 可额外提交 `dining`：`max_cost_cny`（可省略，1–1000）、`max_cook_minutes`（可省略，5–240 的整数）、`flavors`（清淡/咸鲜/甜口/香辣）和 `preferred_scenario`（self_cook/takeout/dine_in/convenience）。`GET /profile` 返回同一结构。推荐先按已确认过敏原、忌口、营养预算、估算单餐费用过滤；自煮还按备餐+烹饪分钟数过滤，再按营养和口味排序。接受推荐时按选择的份数重新校验费用和最新偏好，超出则返回 `HARD_CONSTRAINT_VIOLATION`。预算价格为静态 Demo 估算值，并非实时价格或商家报价；若设置费用上限，未知价格的候选不会通过过滤。没有安全候选时返回空列表，不自动放宽硬约束。迁移 `004_dining_preferences.sql` 为既有数据库增加独立用餐偏好表及菜谱元数据列；启动时内置菜谱会回填 Demo 估算数据。回滚前应停服并备份数据库；SQLite 不支持无损直接撤销新增列，需迁移到新库并重建旧表结构。

隐私接口的 `category` 可选 `all`、`diet`、`fitness`、`agent`、`profile`。导出返回可读 JSON；分类导出会包含该类别清空时连带移除的推荐、诊断等记录，方便先备份。服务端 `POST /privacy/delete` 必须提交 `{"category":"diet","confirmation_phrase":"DELETE_DIET"}` 形式的精确确认短语；先调预览接口查看记录数量和影响。`diet` 清账本及相关 AI，`fitness` 清运动/设备及相关 AI，`agent` 清推荐/对话/识餐及诊断但保留账本，`profile` 重置档案/目标并断开设备但保留账本，`all` 清除个人记录并恢复空白档案。服务端清空不可撤销；旧备份、已导出的 JSON 和系统外部 Health Connect 原始数据不随之删除。Android 端执行 `fitness`/`profile`/`all` 清空前会阻止新的健康数据同步，成功后关闭自动同步并尝试撤销本应用的 Health Connect 系统权限；若系统撤权失败，需在系统设置中手动处理。当前服务端不落盘保存原始识餐照片，Android 加密照片草稿由客户端在清空 `diet`/`agent`/`all` 成功后本地删除；若未来启用服务端文件持久化，必须同步实现二进制文件清理。`all` 还会清除客户端保存的访问令牌，需要重新配置连接。清空前建议停服备份 SQLite；恢复时停服，将备份数据库及 WAL/SHM 一致性文件恢复，或使用 SQLite 在线备份生成的完整副本。

## 验证与备份

迁移 `030_activity_profile.sql` 增加可空 `profiles.occupation_activity/average_steps_per_day`，及活动画像的来源、更新时间和独立修订号。`PUT /profile` 使用原 `profile.version`，可部分提交，例如 `{"version":"读取到的档案版本","occupation_activity":"walking","average_steps_per_day":8000}`。职业类别为 `seated/standing/walking/physical/mixed` 或 null；步数为 0–1000000 的整数或 null（技术范围，不是真实性保证），0 与未知不同。未知请求字段及伪造只读来源字段会被拒绝。

`GET /profile` 返回 `activity_profile_source`、`activity_profile_updated_at` 和 `activity_profile_version`：只有活动等级、职业活动或平均步数实际改变时记录 `user_reported`、时间并递增画像修订；同值保存和其他档案修改不重写该组来源时间。旧档案的新增字段为 null，保留既有活动等级和目标快照，不制造职业、步数或已验证来源。画像版本用于追溯，写入仍使用整个基础档案版本。分组来源不代表每个字段经过设备或医学验证，也不等于完整的逐字段生效历史框架。

职业/平均步数是用户自填背景，不自动映射活动等级、不代替当天计步、不另折算 kcal。标准等级或明确的自定义系数决定活动模式 TDEE；已确认观测校准仍使用固定 TDEE。预算继续按 PRD 的 `max(TDEE, BMR + 去重活动消耗)` 计算。当前画像和来源版本进入新目标输入快照及确认指纹；即使数值 TDEE 未变，旧目标预览和旧 Agent 上下文也不能覆盖新资料。导出包含新字段；运动清空保留自填画像，档案/全量清空重置字段与来源。

迁移 `030` 的历史验证：后端 246 项、Flutter 87 项、真实 Dart HTTP 62 项、Agent HTTP/SSE 11 项通过；当前源码及 APK 已继续更新到下面的 `031`。

迁移 `031_profile_field_provenance.sql` 增加字段事件及校准源样本关联。`GET /profile/fields` 返回当前值、来源/生效/更新时间、用户复核状态与字段版本，以及当前目标创建时冻结的输入依据。无设备时 56 项，每个设备连接增加 5 项；列表型偏好整体追踪。历史缺失来源/时间保持未知，不回填全档案的更新时间。`GET /profile` 仅携带用于上下文失效检查的 `provenance_version`，不返回完整字段历史或目标内的来源字典。

`POST /profile/fields/review` 仅接受 `{"version":"读取到的根版本","field":"profile.height_cm","field_version":"读取到的64位字段版本","action":"review"}`，撤销用 `unreview`。它只改变用户复核注释，不修改值或既有目标；原始未知来源仍未知。只读输出/连接/隐私字段或空值不可复核；并发、旧字段版本或清除前版本返回 409。实际值变更后复核状态重置，未确认目标/迟到 Agent 上下文随来源版本失效。`GET /profile/fields/history?field=profile.height_cm&limit=20&offset=0` 返回只读分页事件及历史版本；变化后应主动重读，不混合分页结果。

设备导入分别记录体重/体脂样本和实际时刻，派生记录与目标更新同事务提交。不同时刻或无法核实的体脂不用于同次配对校准；复核不能改变此条件。源样本删除清除引用其健康详情的校准/目标，包括未采用观测中的副本；新记录纳入分类导出/清除。详细边界见 [字段来源与复核说明](../docs/字段来源与复核说明.md)。

迁移 `031` 的历史验证：后端 263 项、Flutter 93 项、真实 Dart HTTP 70 项和 Agent HTTP/SSE 11 项通过。当前源码和 APK 已继续更新到下文的 `032`。

迁移 `029_goal_details.sql` 增加 `goals.target_date` 和 `calorie_adjustment_override`。阶段目标的预览/确认接口接受可空 `target_weight_kg/target_date/calorie_adjustment_override`，例如 `{"goal_type":"fat_loss","target_weight_kg":65.5,"target_date":"2027-02-01","calorie_adjustment_override":-350.25}`。新日期须为有效 `YYYY-MM-DD`，不早于用户时区今天；日期仅用于计划，不保证达标，也不自动终止已生效目标。已过计划日期不会阻止现有目标的代谢/测量重算。

调整留空/null 采用阶段默认（减脂 -400、增肌 +250、维持/恢复 0 kcal）；明确 0 是手工零调整。数值沿用应用技术输入范围 ±1000000，不代表医学安全范围；超出 PRD 的阶段建议范围会提示复核。调整作用于活动系数或观测校准的 TDEE，之后仍按现有营养锁定及自动摄入下限分配，并展示实际依据。`warnings` 为预览提示数组，`inputs` 保存实际调整、手工标记、计划日期及目标体重。确认须提交原字段和 `preview_fingerprint`；任一详情、当前档案/目标或日期改变会拒绝旧预览，创建仍返回 HTTP 201。

新目标保存完整详情并结束旧阶段，旧快照不回写；后续代谢设置、测量和校准来源切换保留本阶段详情。新列默认 null，不从旧 `calorie_adjustment` 数值猜测手工来源，旧行及目标快照原样保留；新行的旧列同步记录该次实际采用的调整。导出/档案清空沿用既有范围。目标 ID 也进入 Agent 上下文复核，资料不完整而没有生效营养目标时仍能识别阶段已变。

截至迁移 `029` 的历史验证：完整后端 235 项、Flutter 81 项、真实 Dart HTTP 55 项及 Agent HTTP/SSE 11 项通过，日志位于 `tmp/prd-qa/goal-details-*.log`。当前源码和 APK 已继续更新到 `032`，这些历史结果不替代最新验证。

迁移 `028_metabolic_calibrations.sql` 已接入。旧用户默认继续 `tdee_method=activity`，不为旧记录制造校准。`GET /profile` 的 `metabolism` 增加 `tdee_method/active_calibration_id`，顶层 `calibration` 只含生效校准概要，不包含原始观测快照。

`POST /metabolism/calibrations/preview` 请求 `{"version":"读取到的档案版本","action":"calibrate","days":14,"intake_complete":false,"measurements_reviewed":false}`；天数可为 14–28。未确认完整性也能先查看数据覆盖，但不可采用。窗口截至用户时区的昨天；只用实吃且未删除餐食，每日无记录为 `null`。每日选最后一次实际测量，同次体重与体脂可用时才参与拟合；至少 7 个不同日期且首末 3 天各有一次。原时间无法定位、无时区、设备日期不一致、同日旧测量及缺失体脂均明确列出未采用原因。

计算方法为本地 `observed-body-energy-v1`：按体重和体脂估算身体储能的线性变化，以平均已记录摄入减去储能变化率得到观测期平均消耗。需先选择阶段并完善当前 BMR 输入，继续执行特殊人群限制。估算须为正，且在本应用 1–5 倍 BMR 的技术范围内；越界会拒绝采用，不裁剪成范围内数值。拟合标准误只描述拟合波动，不能当作总体误差或个人精度保证。原始研究与参数适用边界见 [实现说明](../docs/趋势校准实现说明.md)。

确认后 `POST /metabolism/calibrations` 提交相同请求及 `preview_fingerprint`；单事务复核当前资料、目标、实吃、测量和日期，再写入不可回写的快照、新来源及目标。过时或重复确认返回 409。BMR 仍来自原公式/手工配置，营养锁定保留；校准 TDEE 不再乘活动系数，也不随新测量自动重新拟合。`GET /metabolism/calibrations` 提供当前状态与最近 20 次概要，`GET /metabolism/calibrations/{id}` 提供只读快照。恢复活动系数使用相同预览/确认接口，`action=use_activity_factor`，仅提交版本和操作；历史校准保留。

校准快照与原摄入/测量建立显式关联。饮食清空删除相关快照及校准目标；删除设备历史也清除引用这些测量的校准，即便目标的最新体重来自手工记录。清除生效校准后保留 `tdee_method=trend` 但清除生效 ID，停止预算和自动方案，要求用户重新校准或明确恢复，避免悄悄改用其他来源。档案/全量清空则显式重置来源。无关设备历史清空不删除手工校准及无关目标历史，导出/删除预览使用同样的关联条件。

目标在日期级别替换时，将此前当日生效区间结束于前一天，保留其数值和输入快照；避免新校准目标被删除后，旧目标因同一天区间重叠而重新生效。升级前沿用一致备份；本轮没有对正式个人库迁移或写入测试。

迁移 `027_measurement_history.sql` 增加测量请求键及输入指纹，旧记录保持空值，不回填虚构请求。`027` 时历史使用 `limit/offset`，当前已被 `037` 的 `cursor`、`history_version` 和 `next_cursor` 契约取代，详见文末测量游标章节。每条历史含实际测量时间、体重、可空体脂/腰围、来源、设备样本关联和录入时间，不返回请求哈希。当前 `038` 排序使用精确时刻键，旧的 `julianday` 排序已替换。

`POST /measurements` 必须提交上述 `version`（`GET /profile` 也返回 `measurements_version`）。这是新增记录的隐私代次版本，其他测量追加不会使其失效，个人数据清空或隐私策略变更后旧版本返回 409。`weight_kg` 须为 JSON 数字且在 25–350；可空 `body_fat_pct` 为 0–100，可空 `waist_cm` 为 1–300。范围是输入约束，不是医学安全判定。省略 `measured_at` 表示记录当前时刻；显式提交时须为带时区的 ISO 时间，统一保存 UTC，拒绝空值、无时区或未来时间。

携带 `Idempotency-Key` 时，同一内容重试不会重复创建测量或重算目标，不同内容复用原键返回 409；隐私代次先于写入检查，已清空的旧草稿不能重建记录。Flutter 把待重试的时间、数值、版本和原服务地址一同加密保存，明确放弃前保持原内容；档案/全量清空删除该草稿。新增历史测量不覆盖原记录，也不会替换时间较晚的当前测量；最新计算输入未变时保留原目标快照。测量写入和需要的目标重算仍在同一事务中回滚。

腰围和测量时间均进入现有个人数据导出/清空范围；旧数据库中的原时间不猜测、不改写。设备侧遗留的无效/缺失时间仍需单独检查，不能将本轮手工入口校验当作全部设备数据质量验收。趋势校准的实现与待验收部分见 [校准实施说明](../docs/趋势校准实现说明.md)。

迁移 `025_metabolism_settings.sql` 增加 BMR 来源、手工 BMR、自定义活动系数及持续生效的营养目标锁定。旧档案继续使用原公式和活动等级，锁定为空；旧目标和输入快照不回写。`GET /profile` 顶层返回 `metabolism`，其 `version` 与基础档案共用，以保护所有影响计算的输入。

先 `POST /metabolism/preview`，完整提交 `version`、`bmr_method`（`mifflin/manual`）、`manual_bmr_kcal`（数字或 `null`）、`activity_factor_override`（数字或 `null`）、`locked_fields`（对象）及 `target_eligibility`（下文枚举）。确认后向 `PUT /metabolism` 提交相同内容及预览返回的 `input_fingerprint`，字段名为 `preview_fingerprint`。预览只读；保存时在同一事务中复核资料、测量、当前目标和营养目标，写入设置及新的目标快照，冲突返回 409，持久化失败整体回滚。未确定阶段或缺少计算资料时可保存待用设置，但不能用缺失资料的适用设置替换已有有效目标；明确不适用或尚未确认时允许保存并暂停自动目标。

手工模式要求正数 BMR，生成目标仍需 18–120 岁生日及阶段目标；无需为了公式补填性别、身高或体重。公式模式需要这些实际资料。自定义活动系数为 `1..5`，`null` 使用档案活动等级；手工 BMR 和锁定项接受至多 1,000,000 的数值。上述范围是应用输入约束，不能作为医学安全范围。自动目标还须通过下述适用范围检查，手工 BMR 和锁定值不能绕过。

`locked_fields` 只接受 `kcal/carb_g/protein_g/fat_g/fiber_g/water_ml`，省略即解锁。热量和饮水须大于零，其他项可为零，饮水须为整数毫升。锁定热量时按剩余能量分配未锁定宏量；三项宏量全部锁定时按 4/4/9 计算供能；若热量也锁定，两者差须在 1 kcal 的显示舍入范围内。仅锁部分宏量时，总热量至少包含锁定宏量的供能，预览明确显示此分配依据，不改动锁定值；锁定总热量不足以容纳锁定宏量则拒绝保存。未锁定宏量按阶段比例分配剩余能量。纤维/饮水未锁定时沿用既有 25 g/2400 ml 默认值。

测量或阶段改变后使用相同锁定配置重算。手工 BMR 及锁定值保留输入精度，只有自动计算的结果按现有显示规则舍入；快照保存模式、活动系数、锁定项、分配依据、档案版本及算法版本。既有自动热量下限 1200 kcal 作为产品规则保留并在相关预览中说明，不代表个体安全评估。公式依据为 [Mifflin 1990 原始研究](https://pubmed.ncbi.nlm.nih.gov/2305711/)；[NIDDK 体重规划工具](https://www.niddk.nih.gov/health-information/weight-management/body-weight-planner)也明确限定成人且不适用于妊娠或哺乳期。观测校准已完成本地合成/接口/界面验证，不提供长期体重预测，未验证真实人群精度。

迁移 `026_target_eligibility.sql` 增加 `target_eligibility/target_eligibility_checked_at` 及目标的 `suspended_at`。适用范围枚举为 `unknown`（默认、未确认/不确定）、`eligible`（用户确认排除情况均不适用）、`pregnancy_lactation`、`special_condition`。非 `eligible` 状态不生成目标或激活阶段目标；无成年生日也不能通过。设置通过相同预览和确认事务保存，确认时间由服务端写入，不收集病名或诊断明细。

保存不适用/未知状态时，现有目标记录暂停时间，所有目标读取统一使用用户时区，以暂停的本地日期为起点排除当天及之后的目标；此前日期仍按原快照计算。每日预算、周期能量/宏量及习惯统计均遵循该规则，缓存随目标更新失效。重新启用先只读预览，确认后建立新目标，不解除旧快照的暂停标记。旧用户升级时默认未知，旧目标同样记录暂停时间而保留数值和输入快照。

推荐、对话生成及尚未接受的方案确认也复核适用范围，拒绝返回 `409 TARGET_NOT_APPLICABLE`，不使用无目标时的固定热量参考绕过检查；进行中的回复依照档案版本拒绝迟到发布。已确认入账的重复查询仍返回真实账本状态。手工餐食/饮水及识餐复核不受该自动方案检查限制。此机制依据用户填报，无法识别未披露的健康状况，也不代表医学适用性评估；不适用时应寻求专业指导。新接口要求同时更新 APK 和服务端，并重启加载迁移。

迁移 `024_profile_versions.sql` 增加训练/饮食偏好的独立修订与饮食偏好更新时间。`GET /profile` 的 `profile.version`、`training.version`、顶层 `preferences_version` 分别用于 `PUT /profile`、`PUT /training-profile`、`PUT /preferences` 的 JSON `version`。它们是不透明字符串；基础资料与训练偏好未提交的字段保持当前值，饮食偏好须完整提交 `allergies / restrictions / preferences` 三组列表，可另附 `dining`。不匹配返回 409，缺失版本或错误类型返回 400。旧偏好的更新时间不可推断时保持空值，不编造迁移时间。

`POST /goals` 强制要求 `POST /goals/preview` 返回的 64 位 `input_fingerprint` 作为 `preview_fingerprint`，不再允许跳过预览。预览绑定资料版本、隐私代次、最新测量、当前目标/营养目标及请求的目标体重。校验、结束旧目标和写入新目标在同一写事务中执行；过时指纹返回 409。基础资料、手工测量或设备测量更正时，相关目标重算与本次资料/测量写入共享事务，失败整体回滚。设备历史清除后的重算使用新的独立事务读取当前数据。

推荐和对话写入前复核生成时的档案/目标/饮食限制；生成期间过敏限制改变的迟到回复不会发布。结构化对话方案在写入前也按当前饮食预算校验。Flutter 的目标冲突提示提供“重新预览”，重新读取后仍需用户再次确认。此版本需后端与 APK 同步更新；旧版缺少版本或预览指纹的写入会收到校验错误。

迁移 `023_ledger_versions.sql` 增加餐食和每日饮水的修改版本。`GET /meals/{id}`、餐食列表中的 `version` 是不透明字符串；`PATCH /meals/{id}`、Android 对应的 `POST /meals/{id}`、`DELETE /meals/{id}` 均须在 JSON 中传入读取到的 `version`。删除响应返回新的版本，5 秒内的 `POST /meals/{id}/restore` 使用该删除版本。仍处于已删除状态的重复删除请求返回同一删除结果，不重复生成事件；恢复后的旧删除请求会被拒绝。

`GET /water-logs/days/{date}` 返回 `local_date / total_ml / version`，营养日汇总附带同一状态的 `water_version`。`PUT /water-logs/days/{date}` 必须提交 `total_ml` 与读取时的 `version`；新增饮水仍使用 `POST /water-logs` 和原幂等键。任何新增、修改或删除饮水行均更新该日版本，其他日期互不冲突。版本还绑定隐私策略代次，防止清空后的空白日重新使用旧页面版本。

缺少/无效版本返回 400，过时版本返回 `409 VERSION_CONFLICT`，不会写入部分食物项或覆盖新总量。检查和修改在同一 SQLite 写事务中完成；客户端不能通过自动读取新版本并重提来绕过用户的冲突决定。餐食和饮水读取也使用一致读快照。版本元数据随饮食数据导出和清空。后端和 Flutter 同步更新；升级前自动备份，回滚沿用下方停服恢复到新库路径的流程。

饮水新增量和修正总量必须是整数毫升；布尔值、小数及超范围值返回校验错误，不截断。餐食编辑中的状态、餐别和备注也在入口检查基本类型，再在写事务中检查真实状态迁移。

迁移 `022_privacy_policy.sql` 新增隐私策略和单调递增的策略版本。`GET /privacy/settings` 返回共享、保留天数和版本；`PUT` 必须完整提交 `agent_sharing_enabled`（布尔）、`chat_retention_days`（0/30/90）、`photo_retention_days`（-1/0/7）及读取的 `version`。过时版本返回 409，不能用旧设置覆盖新决定。新安装及已有数据库升级后均默认关闭第三方 Agent 共享，需在 Flutter 个人隐私页明确授权。原图不落盘；照片保留设置由客户端同步到本机加密草稿，离线时遵循上次同步的本机策略。

对话保留 0 表示不保存正文：多轮消息、未确认方案及任务结果仅在内存中保留，闲置 30 分钟、`POST /agent/chats/{id}/close`、确认入账、策略切换或停服时清除。任务只持久化状态、输入指纹等元数据，已清除正文的成功任务返回 `CONTENT_NOT_RETAINED`，不能恢复为一份空建议。改成 0 时立即清除已有消息、对话任务结果及对话审计输出。有限期限的正文在读取时过滤，启动、策略保存及每小时后台清理时删除；审计与终态任务保留 180 天，诊断报告保留独立证据、模型及指纹，长期存在。诊断日志最长 14 天，另受现有容量上限限制。

关闭共享会撤销当前本地上游连接；任何隐私策略变化或分类清空均使旧策略任务无法迟到写回。远端模型的计算、计费和数据保留依赖供应商，关闭本地连接不代表远端删除。清空全部数据会重置共享授权和默认保留值，版本继续递增。保留清理针对当前运行数据库；既有备份、导出文件和第三方副本需另外删除。升级前沿用迁移前一致备份，回滚时停服并恢复到新数据库路径，不直接删列或覆盖正式库。

HTTP 5xx、资讯/备份后台任务失败、诊断 Agent 调用失败和 PDF 字体加载失败会记录脱敏诊断日志：保留异常链类型、业务错误码及代码文件名/函数名/行号，HTTP 日志另带 `request_id`。日志不记录异常原文、局部变量、请求内容、令牌或完整磁盘路径；详细代码栈仅写入服务端日志，不加入客户端错误响应或 `/diagnostics/logs` 返回值。诊断 Agent 失败仍采用已有规则结果；字体仅在已知加载错误时继续尝试既有候选，其他异常交由统一异常边界处理。

`python -m unittest discover -s tests -v` 运行服务端单元/集成测试。服务启动后会立即通过 SQLite 在线备份 API 创建当前上海日期的日备份和本 ISO 周的周备份，之后每小时检查一次；相同日/周不重复生成，分别最多保留 7/4 份。迁移已有数据库前会额外生成 `pre-migration` 快照；如果备份失败，迁移中止。手工和迁移前备份不受自动轮换影响。备份都带 JSON 清单，记录 SHA-256、数据库完整性/外键检查通过后的表计数与迁移版本。SQLite 处于 WAL 模式时**不能**只复制运行中的主 `.sqlite3` 文件。

在 `server/` 下可运行：

```powershell
python tools/db_backup.py create
python tools/db_backup.py verify 'data/backups/nutripulse-manual-<时间戳>.sqlite3'
python tools/db_backup.py restore 'data/backups/nutripulse-manual-<时间戳>.sqlite3' 'data/restored.sqlite3'
```

恢复命令先校验备份，再写入**不存在**的新数据库路径，拒绝覆盖现有数据库及已有 WAL/SHM 文件；恢复后再次核对哈希、表计数、迁移版本和 SQLite 完整性。正式切换时先停服，保留原库及 WAL/SHM 文件，将 `NUTRIPULSE_DB` 指向新路径并启动服务，核对健康检查与关键记录；若不符，停服后重新指向原库即可回滚。不要在服务运行时直接复制/替换数据库。备份和 JSON 导出均包含明文个人健康数据，请将备份目录放在仅本人可访问的位置，不要上传公开网盘；当前 Demo 尚未实现加密备份。

执行 `python tools/generate_sample_report.py` 可用临时合成数据库生成一份非个人数据的 PDF 样例于 `../output/pdf/NutriPulse_analytics_sample.pdf`，用于检查 A4 排版与中文字体；脚本不会读取或改写正式数据库。

## 饮食限制与自报过敏分级（032）

迁移 `032_allergy_severity.sql` 保留过敏原记录 ID、备注和启用状态，把旧默认 `avoid` 改成明确的未分级 `unknown`，新表默认值也为 `unknown`；其他已记录分级保留，不推断医学程度。普通档案新增 `allergy_severities` 映射，支持 `unknown/mild/moderate/severe`，均为自报，所有等级仍按硬约束排除对应过敏原。映射作为 `diet.allergy_severities` 接入来源/复核/历史及分类导出/清除，当前无设备字段总数为 57。

`GET /preferences/catalog` 返回支持的过敏原、分级、模式和食材。`POST /preferences/preview` 提交原 `version/allergies/restrictions/preferences` 列表，可附 `allergy_severities/dining`，只读返回规范化 `values`、逐项 `mappings`、`warnings` 和 `input_fingerprint`。`PUT /preferences` 必须提交同一原请求及 `preview_fingerprint`；旧版无预览的写入返回 400，改动原文/分级/限制/映射目录或版本过期返回 409。完整分级映射须恰好覆盖当前过敏原；省略整个映射表示保留留存项原分级，新登记项未报告时明确为 `unknown`。当前客户端与后端须配套更新。

自由文本只映射支持的标准模式、明确食材及别名，未知或同名歧义不猜测。旧未知限制在 `dietary_review_issues` 中列出，自动推荐/方案校验返回 `DIETARY_REVIEW_REQUIRED`，须重新映射确认。规则同时用于推荐、菜谱替换、对话和确认入账；原有未知食材不因模型声明而获得合规身份。模式分类仅覆盖有限内置目录，清真/洁食和无麸质要求在缺少认证/批次/制作链证据时不产生声称合规的候选。已经修正麸质直接映射小麦的旧逻辑，二者分开记录。

截至迁移 `032` 的历史验证：后端 279 项、Flutter 101 项、真实 Dart HTTP 76 项、Agent HTTP/SSE 11 项通过。当前源码和 APK 已继续更新到下面的 `033`。

接口例子、支持范围及 FDA 资料依据见 [饮食限制与过敏分级说明](../docs/饮食限制与过敏分级说明.md)。

## 加权饮食偏好与排序依据（033）

迁移 `033_weighted_diet_preferences.sql` 为菜谱增加可空的菜系/辣度及标签来源，扩展用餐偏好的 `flavor_weights_json` 与 `preferred_scenario='any'`。保留原场景、费用、烹饪时间和口味选择；旧同等口味选择各转换为单位权重，不推断个人强弱。内置准备方式的编辑标签源为 `demo-preparation-tags-v1`；不覆盖已有分类来源，不把同 ID 的自定义菜谱猜成官方做法。未知标签不计偏好贡献。

`GET /preferences/catalog` 增加 `flavors` 和 `preference_categories`，支持 `like_food/dislike_food/cuisine/spice/scenario`。新编辑器可多项赋权并保留小数；不支持的旧类别显示原值，须明确处理。菜系/辣度/场景及逐项口味权重范围 -1–1，食材喜恶强度为 0–1；同类别标签不能重复。`dining.flavor_weights` 必须恰好覆盖 `flavors`，非空口味不再隐含强度。原版本/预览指纹确认机制继续适用，新客户端与服务端须配套更新。

明确选择四种单一场景时仍先筛选该场景；选择 `any` 后跨场景比较，场景权重只进入场景分，不在偏好分中重复计算。所有软偏好均不能越过过敏、忌口、费用、热量或自煮时长限制。排序版本为 `recommend-v4-preferences-<配置指纹>`；Agent 可解释安全候选，返回的排列不能覆盖服务器规则。新推荐冻结实际偏好、分项、命中贡献和目录标签来源，旧证据缺失保持 null。`GET /recommendations/{session_id}` 为带鉴权的只读快照接口，返回这些冻结依据；个人清除按原推荐会话范围清除它们。

迁移 `033` 历史验证：后端 295 项、Flutter 110 项、真实 Dart HTTP 81 项及 Agent HTTP/SSE 11 项通过。后续 `034` 训练偏好阶段为后端 316 项、Flutter 121 项、Dart HTTP 90 项及 Agent 11 项；这些是历史阶段数值，当前源码和安装包的验证状态见下方测量复核章节及 PRD 落实检查。

公式、迁移和数据边界见 [加权饮食偏好与排序依据说明](../docs/加权饮食偏好与排序依据说明.md)。

## 训练偏好与计划匹配（034）

`GET /training-profile/catalog` 提供独立训练目标、支持器械和完整动作名目录。`PUT /training-profile` 新增 `goal_type/equipment_confirmed/pain_notes/liked_exercises/avoided_exercises`，沿用训练版本及字段来源。旧器械保留但未确认，训练目标未设置；不从营养阶段推断训练目标。伤痛和限制只作当前提醒，不生成医疗处方。

`GET /training-plans?profile=true` 按当前目标、水平、天数、时长、已确认器械和完整动作名排斥筛选，喜欢动作仅排序；完整目录仍可浏览和手动选择。`profile_match` 返回理由、要求、来源及训练版本。官方匹配标签为 `official-template-requirements-v1`：补充代码/名称一致的第二版模板，不重写处方/历史；其他模板或缺失元数据保持未知。

`POST /training-plans/{id}/enroll` 接受可选 `training_version` 和 `Idempotency-Key`；界面总是提交读取时版本，并在一次确认表单中固定内容和键。同键异内容 409；相同内容返回原记录当前状态，`STOPPED` 不重建日程。版本检查与停止原计划/新增日程同事务。新启用冻结当时配置/来源/匹配依据；活跃计划另返当前提醒与官方 `replacement_suggestions`，替代仍须手动填写原因并可携带训练版本。

档案导出/清除覆盖新增配置、来源、启用快照和请求内容；清除后保留运动账本/日程并记录快照清除时刻。运动分类清除仍清除全部训练记录。旧启用没有历史快照时不拿当前偏好补齐。实现与验证边界见 [训练偏好与计划匹配说明](../docs/训练偏好与计划匹配说明.md)，最新完整回归见 [PRD 落实检查](../docs/PRD落实检查.md)。

## 测量变化复核

`POST /measurements/preview` 只读比较前后 7 天各字段最近的有效测量，返回标准化候选、规则/相邻来源和 `input_fingerprint`。体重差达较小值的 5%、体脂差达 5 个百分点、腰围差达 5 cm，或同刻数值冲突时提示。这是 Demo 录入核对参数，不是医学异常阈值；未知原时间保持未知，设备体脂使用独立字段时刻。

`POST /measurements` 支持 `review_fingerprint`；触发提示却缺少确认返回 409 `MEASUREMENT_REVIEW_REQUIRED`，输入或比较依据变化返回 409 `VERSION_CONFLICT`。写事务中复算，确认后保存原值，不自动修正/删除。正常值也可携带指纹绑定比较；幂等重试仍复用原内容，成功请求不因新增邻居而重复保存。`GET /measurements` 和当前档案增加动态 `measurement_review`，不把它冒充历史确认审计或字段复核。无需新迁移，但客户端与当前后端源码须配套更新；旧 `034` 源码没有新预览接口。

测量/身高阶段历史验证：后端 338 项、Flutter 132 项、Dart HTTP 98 项、Agent HTTP/SSE 11 项通过。当前源码及安装包已继续更新到后面的 `035` 头像章节；旧日志保留，不代表当前全部验证状态。

身高也加入录入核对：`GET /profile` 返回 `height_review_rule`，`PUT /profile` 接受严格布尔输入 `height_reviewed`。相对当前档案改动达到 5 cm 却未确认时返回 409 `MEASUREMENT_REVIEW_REQUIRED`；先检查档案版本，再在同一事务比较、保存并重算目标。首次填写、未变、小于阈值或允许清空不触发额外确认。此为 Demo 录入参数，不是医学阈值；确认输入不持久化为字段复核标签，不进入计算/导出。无需新迁移，客户端和服务端源码须配套更新。

## 头像与加密本机数据（035）

`GET /profile/avatar` 返回当前 JPEG、尺寸、内容指纹、更新时间和独立头像版本；`POST /profile/avatar` 必须带请求键，接收版本、Base64 及类型，移除时明确图片为 null。图片格式实际解码后去元数据并等比例缩小至最长边 512 像素。只保留当前图，来源/请求历史不复制旧图；头像不发送给 AI、不改变营养输入或目标。

普通 `GET /profile` 只含头像元数据；`include_avatar=true` 让个人页在同一数据库快照读取图片。请求去重先隔离隐私代次，再识别已完成操作；后续换图/移除时旧请求返回 `superseded` 和当前头像，不重新写回旧图。图像、请求及来源纳入档案导出/清除。客户端验证完整解码后清理未决请求和旧缓存；原生加密存储改为后台串行 I/O、检查同步提交结果。

截至 `035` 的历史验证：完整后端 351 项、Flutter 145 项、Dart HTTP 105 项、Agent HTTP/SSE 11 项和原生专项 2 项通过，静态分析无问题。01:58 APK 已检查包内代码与签名，日志为 `tmp/prd-qa/avatar-*.log`；原生直接 instrumentation 为 `OK (2 tests)`，初次缺 UTP 插件的运行未计通过。全部使用隔离合成数据，QA 与只读模拟器已关闭，正式个人库未迁移或写入。后端和客户端需配套升级到 `035`；部署前沿用自动备份，不能把测试库用于个人运行。详见 [头像与本地隐私说明](../docs/头像与本地隐私说明.md)。

## 运动请求与固定计算依据（036）

`GET /workouts/context` 返回当前新增运动的 `version`。`POST /workouts` 必须同时携带此版本和有效 `Idempotency-Key`；同一键换内容返回 409，原内容重试返回原账本。事务内先检查隐私代次，清空数据或变更策略后，旧请求不能再次写入，即使此前已经成功。跟练还须提供计划日返回的 `session_version`，处方组数/次数或替换历史变化会拒绝旧记录。

未记录体重时，MET 试算/自动保存返回输入错误，不再使用默认 70 kg；可先补录体重或手工提供 `kcal`。新 MET 记录的 `calculation_inputs` 保存实际采用的体重、测量时间/来源、测量标识、分钟、MET 及计算版本。旧依据保持未知；之后修改体重或重试不会自动重算账本。删除测量时，数据库触发器清除保留账本中的对应体重副本，热量和容量保留。档案导出新增 `workout_calculation_inputs` 视图。

客户端把尚未发送的草稿与已经准备发送的请求区分保存，发送前先加密持久化完整版本和内容。重开、断网及响应丢失不自动换版本、请求键或服务地址。损坏草稿可明确清除，清除前应核对账本。旧版未携带版本的客户端须配套更新，不能自动绕过版本检查。部署沿用迁移前备份，回滚恢复至新数据库路径并使用配套旧代码。

`036` 验证：后端 365 项、Flutter 158 项、Dart HTTP 108 项和 Agent HTTP/SSE 11 项通过，静态分析无问题；日志为 `tmp/prd-qa/workout-*.log`。未改原生实现、未写入正式个人库；真实模型/设备和完整发布验收仍待完成。详见 [运动保存与计算依据说明](../docs/运动保存与计算依据说明.md)。

## 测量历史游标（037）

`GET /measurements?limit=20` 返回 `items/total/limit/version/history_version/next_cursor`。下一页原样使用 `cursor`；`next_cursor=null` 表示结束。`version` 是新增测量的隐私代次，`history_version` 是本次历史及比较依据的修订版本。测量/来源事件增删改会递增历史修订，旧游标返回 409；客户端保留输入并明确重新读取。幂等重试不新增记录，不使游标失效。旧 `offset`、空白/损坏游标和无效条数返回 400，禁止静默回第一页。

迁移增加 `measurement_history_versions` 和时间查询索引，原测量、来源事件及未知时间保持。全量清空后的新用户计数由触发器建立，隐私代次继续拒绝旧游标。客户端与后端须配套升级，沿用迁移前备份和恢复至新路径的回滚方式。

`037` 验证：完整后端 375 项、Flutter 164 项、Dart HTTP 110 项、Agent HTTP/SSE 11 项通过，静态分析无问题；日志为 `tmp/prd-qa/measurement-cursor-*.log`。50,000 条合成测量的三次单页查询约 193–202 ms，不构成并发 P95。正式个人库未写入；同来源同时间唯一性、设备测量修订与其他资源仍需继续。详见 [测量历史游标与一致性说明](../docs/测量历史游标与一致性说明.md)。

## 精确测量时刻与手工同刻约束（038）

迁移增加物化 `measured_at_key` 和索引，统一档案、MET、历史游标、周趋势、录入比较及校准配对的时间选择。完整带时区时间支持最多 9 位小数秒，保留纳秒差异，不用浮点秒或溢出的纳秒 int64。测量比较版本为 `measurement-entry-review-v2-exact-time`。未知/无时区旧时间保留原文，历史 `time_status=unknown`、档案 `measurement_time_status=unknown`，不用于新的自动估算。

手工同一时刻（含时区等价表示）预览/新增返回 `409/MEASUREMENT_TIME_CONFLICT`，数据库触发器也阻止新的同刻手工记录。原请求键相同、规范化内容相同的重试仍去重；旧重复组原样保留，不自动加时间偏移、合并或删除。新设备体重/体脂样本必须提供实际 `start_at`，禁止用导入时刻替代，缺失/无时区/坏格式时整批回滚。

SQLite 写连接通过应用注册 `measurement_time_key`；备份和普通 SQLite 只读/完整性检查不需注册函数。直接用第三方未注册连接写入不受支持，使用 API/应用连接。配套升级客户端与后端到 `038`，沿用迁移前备份与新路径恢复回滚。

完整后端 391 项、Flutter 166 项、真实 Dart HTTP 113 项及 Agent HTTP/SSE 11 项通过，静态分析无问题。新增后端 16 项（含 HTTP 2 项）、Flutter 2 项及 Dart 3 个断言，涵盖纳秒/时区/实际排序、同刻并发及原键重试、未知时间、真实旧库升级、普通 SQLite 备份读取，以及设备缺失/坏时刻的拒绝和事务回滚。日志为 `tmp/prd-qa/measurement-instant-*.log`。全部使用隔离合成数据，QA 已关闭；未写入正式个人库。设备来源身份、修订追加历史及其他 PRD 要求仍需继续。详见 [精确时间与同刻约束说明](../docs/测量精确时间与同刻约束说明.md)。
