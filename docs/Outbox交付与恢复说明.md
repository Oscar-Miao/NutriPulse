# Outbox 交付与恢复（040）

对应原 PRD §11.3、§13.3、§14.3、§18.3、IT-07。原 PRD 未修改。迁移 `040_outbox_delivery.sql` 增加消费凭证及完成时间/错误分类，既有事件正文保持原样，不补造历史事件。

## 当前消费范围

服务通过 `serve()` 启动 `outbox-delivery` 线程，停止服务时通知并等待该线程退出。它消费现有 `MealLogged/MealStatusChanged/MealRestored/WorkoutCompleted/WaterLogged/WaterAdjusted/DeviceSamplesImported`，失效对应能量缓存；下一次统计查询沿用现有统一账本算法重建。饮水新增现在也同事务产生事件，原幂等键重试不追加第二个事件。

餐食、运动、饮水按事件中的自然日失效。现有设备事件只包含连接和数量，没有完整变更日期；身体测量还可能改变未来目标。因此设备事件按单用户契约失效该用户缓存，不猜测日期，也不改写旧事件。该做法会增加同步后缓存重建成本，仍须通过容量/并发性能门槛，不能据此声称达到 P95 指标。

本次不改变领域写入时已有的事务、去重或缓存触发器。它不是模型调用队列，也不重复创建餐食、运动或目标。§13.3 的 `ProfileChanged/DailySnapshotUpdated` 等完整事件生产与订阅关系尚需继续核对；IT-07 的消费机制通过不等于全部领域事件设计已闭合。

## 原子性与失败

- 每次在 `BEGIN IMMEDIATE` 内取一个到期的 PENDING/RETRY 事件；缓存失效、唯一 `(event_id, consumer)` 凭证和 DONE 状态同事务提交。
- 不持久化容易在崩溃后遗留的“已领取未完成”状态。提交前进程退出由 SQLite 回滚，重启仍可消费；提交后重复交付命中凭证，不重复执行业务效果。
- 已识别的临时 SQLite BUSY/LOCKED/IOERR/FULL/CANTOPEN/INTERRUPT 错误，在可记录失败状态时保存下一次尝试时间。失败后等待 1、2、4、8 秒，累计第 5 次失败转 DEAD。格式错误、不支持的事件及其他永久错误直接 DEAD，不阻塞后续合法事件。
- 事件级失败先回滚 savepoint，避免保留部分缓存变更/凭证；若数据库连失败状态都不能写入，整个事务回滚，外层 worker 记录原始异常链的脱敏分类并等待数据库恢复。磁盘满等真实故障仍需独立验收。
- 持久错误字段只记异常类型/错误码，日志不保存异常原文或事件正文。DEAD 保留原事件，操作人员修复原因后可明确重新排队，不自动复活死信。

分类导出和删除预览纳入消费凭证；所有个人数据分类清空沿用既有事件清除，并通过外键级联删除凭证。消费与清空使用相同 SQLite 写事务边界，不会在清空后迟到生成旧事件的凭证或缓存。

## 本地工具

必须显式指定已经迁移的数据库；工具不默认连接正式个人库、不自动创建或迁移库。`status` 只输出状态数量与最多 20 条死信的 ID/类型/错误分类，不显示正文。

```powershell
cd E:\AndroidProject\AppDemo\server
python tools/outbox.py --db E:\AndroidProject\AppDemo\tmp\prd-qa\示例隔离库.sqlite3 status
python tools/outbox.py --db E:\AndroidProject\AppDemo\tmp\prd-qa\示例隔离库.sqlite3 drain --limit 100
python tools/outbox.py --db E:\AndroidProject\AppDemo\tmp\prd-qa\示例隔离库.sqlite3 requeue <死信的32位事件ID>
```

示例路径须换成实际隔离库。`drain` 每次最多尝试指定数量的当前到期事件；未来重试和 DEAD 不会被它绕过。`requeue` 只接受现存 DEAD，保留原 ID/正文，重置失败计数并排队；PENDING/DONE 不可借此重复投递。

## 验证

`tests/test_outbox.py` 14 项通过：真实数据库的缓存失效/统计重建、持久去重、失败回滚/到期/退避/死信、毒事件不阻塞、并发单次交付、真实子进程提交前退出和重开、清空竞态、线程启停、饮水生产/导出、设备缓存契约、039 旧库升级、显式重排和 CLI。子进程只访问隔离合成数据库；测试退出码 23 用于制造崩溃，不是应用正常退出码。

真实 Dart HTTP 检查新增 2 个断言，并在实际消费线程运行时通过：餐食事件取得唯一持久凭证，清空删除事件及凭证。完整回归记录见 [PRD 落实检查](PRD落实检查.md)，日志为 `tmp/prd-qa/outbox-*.log`。040 仅修改服务端及联调工具，沿用本轮已通过的 Flutter UI/Android 验证，不重复无关原生测试。没有迁移或写入正式个人库。

升级应配套当前后端源码与迁移；沿用自动迁移前备份。回滚须先停服，将旧一致快照恢复到新库路径再切换配置，不直接覆盖正式库或手工删列。
