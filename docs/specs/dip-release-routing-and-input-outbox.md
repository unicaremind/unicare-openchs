# DIP 版本分流与输入事务 Outbox（测试）

后续源 relay 已接到独立 worker 并常驻，进程重启及独立事务探针已通过，见
[源 relay 运行说明](dip-source-relay-runtime.md)。真实业务写入接线仍未完成。

2026-09-19 已验证明确病例输入、按签名版本分流、双 worker 并行，以及源业务事务与
输入 Outbox 的原子提交。全部使用合成病例、临时测试签名和隔离容器，
`production_ready=false`；业务表是测试夹具，没有连接真实 HIS。

## 签名版本分流

可选签名配置 `DIP_SHADOW_INPUT_ROUTING=release_v3` 启用 v3 输入契约。
该值必须同时出现在 registry 的 config 和启动配置；只改环境变量、删除配置或降级到
shared_v2 均不能通过原签名校验。不配置时保留原 v2 通道。

SDK `dip_shadow_routing.input_route()` 根据已验签的 release binding 计算完整 SHA-256：

- subject：`<tenant>.dip.shadow.requested.release.<binding_sha256>`。
- durable：`<原 durable 名>-<binding_sha256>`。
- 输入 stream 显式列出各发布版本的 subject；测试使用 file/limits、无自动过期的 stream。
- producer 和 worker 使用同一计算函数。worker 同时核对 subject、v3 契约和消息中的
  release binding；把 A 消息投到 B 的 subject 仍会被拒绝。

A/B 使用不同 durable 和精确过滤条件。A 暂停时其消息留在 A 通道，B 可继续处理，
无需把旧消息改算成新版本。每个版本仍需显式部署具有有效签名的 worker；这不是
自动创建 worker、发现可用规则包或自动发布规则的机制。

现有 v2 消息不迁入 v3，也不删除旧 durable。迁移时应先排空或明确处置原通道；新提交
使用新签名配置。v1 原始版本无法推断，仍不能自动 upcast。同一版本的无效输入仍会
重试并可能阻塞该版本，尚未增加隔离队列或业务处置台。

## 输入事务 Outbox

SDK `dip_submission_outbox.DIPSubmissionOutbox` 和迁移
`035_dip_submission_outbox` 提供专用输入适配。原通用 `TransactionalOutbox` relay
只等待注入对象的 `publish()` 返回，不能直接视为已满足 DIP 的 PubAck 要求。

`enqueue(session, prepared_event)` 的约束：

- 使用调用方已经开始、已经设置匹配租户上下文的 SQLAlchemy AsyncSession。
- 不创建自己的事务、不提交、不联网。业务写入与输入入队在同一 PostgreSQL 事务中。
- 相同事件 ID 与完整相同 envelope 幂等；不同 envelope 使用同一 ID 则抛错，调用方
  应回滚整个业务事务。重试时复用已经准备好的 envelope，不要重新生成其 timestamp。
- FORCE RLS 按 `app.current_tenant_id` 隔离。输入表保存病例原文，是受限源数据；
  与下游脱敏审计表不同，不能公开导出。

接入调用形态如下（`producer` 已通过测试签名验证，`event` 已由 `prepare()` 固定）：

```python
outbox = DIPSubmissionOutbox(producer)
async with sessions() as session:
    async with session.begin():
        # 由业务服务设置并验证自己的租户上下文。
        await bind_business_tenant(session, tenant_id)
        await write_business_record(session, business_record)
        await outbox.enqueue(session, event)
```

`relay_once(sessions)` 创建自己的短事务，按租户和发布 subject 筛选 pending 行，
使用 `FOR UPDATE SKIP LOCKED`。收到校验后的 stream/sequence PubAck 才将状态改为
delivered；数据库也拒绝缺少 PubAck 的 delivered 行。每次发布最多等待 10 秒，失败
保留 pending、一秒后可重试，只保存异常类型，不记录病例或异常全文。

PubAck 丢失、提交前进程终止可能导致再次发送同一事件，依靠同一事件 ID 和下游持久化
去重处理。签名过期不能绕过校验，待发记录保留。此表必须位于**实际业务写入所在的
同一个 PostgreSQL 数据库**；跨数据库不具备上述原子性。

当前已验证 SDK 适配、真实数据库行为及源 relay 常驻运行；尚未把某个真实业务服务的
写入调用替换为上述事务。`prepare_business_case()` 已强制来源身份/完整性信息，调用方
还需在真实业务事务中接线。

## 复现与证据

基础依赖和清理步骤见 [worker 演练](dip-worker-rehearsal.md)。最终验证实例为
`/tmp/openchs-dip-final-20260919`；新建实例时增加分流开关：

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=scripts \
  python \
  scripts/run_dip_worker_rehearsal.py \
  --unicare <unicare-os-dir> \
  --output /tmp/my-dip-routed-outbox \
  --deps /tmp/openchs-shadow-test-deps \
  --container-processes --release-routing --keep
```

业务事务检查仅接受带本次演练归属标签的独立实例，在该测试数据库应用 035 的实际 SQL
并创建合成业务表。这是迁移 SQL 验证，不是整条 Alembic 历史升级验收。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=scripts \
  python \
  scripts/check_dip_input_outbox.py \
  --unicare <unicare-os-dir> \
  --output /tmp/my-dip-routed-outbox \
  --deps /tmp/openchs-shadow-test-deps
```

最终实例：`/tmp/openchs-dip-routed-outbox-20260919`，保留 PostgreSQL、NATS、两个 HTTP
服务、两个分组 worker；后来又加入两个源 relay，目前共八个容器。A 签名到 2026-09-19 15:20:47 UTC
（北京时间 23:20:47）过期；各版本的精确有效期见 deployment.json。

| 证据 | 实测结果 |
| --- | --- |
| report.json | 七阶段通过；A 待处理 1 条时 B 已完成新请求；A 恢复后处理原积压，双 worker 并行 |
| input-outbox-check.json | 业务回滚原子性、提交后投递、幂等/冲突回滚、无超级权限、跨租户拒绝、PubAck 约束、失败和丢 ACK 恢复、并发 relay 均通过；该请求审计只有 1 条 |
| retained-check.json | 独立 CLI 提交 v3，审计 7→8，A durable ACK 到 stream 序号 9，历史不变 |
| 单元/契约测试 | 25 项、36 子测试通过 |
| 旧 v2 真实持久化回归 | 1 项通过，4.20 秒，1 条警告 |

各 durable 的 ACK 仅代表其过滤通道的进度，不能当作整个输入 stream 的全局处理进度。
此前的 v2 和中间 v3 演练实例已停止，报告保留。生产业务语义、独立 golden cases、
生产审批和真实业务接线不由以上测试替代。
