# DIP 源输入 relay 常驻运行（测试）

2026-09-19，UniCareOS 已增加独立入口：

```bash
python services/platform/data_api/worker.py dip_submission_relay
```

入口运行真实 Data API worker 初始化及 SDK 事务 Outbox relay。它不执行业务数据映射或
HTTP 分组，源数据库必须与业务事务写入位于同一个 PostgreSQL 数据库。

```mermaid
flowchart LR
    T[源业务事务：当前为合成夹具] --> O[dip_submission_outbox]
    O --> R[独立源输入 relay]
    R --> J[按签名版本分流的 JetStream]
    J --> W[DIP 分组 worker]
    W --> A[结果 Outbox 与持久化审计]
```

## 配置与运行边界

| 配置 | 含义 |
| --- | --- |
| DIP_SUBMISSION_RELAY_ENABLED | 默认 false；true 启用；其他值拒绝 |
| DIP_SUBMISSION_DATABASE_URL | 必填 `postgresql+asyncpg://...` 源数据库；不从结果审计数据库自动回退 |
| DIP_SUBMISSION_RELAY_POLL_SECONDS | 默认 1 秒；允许 0.1–60 秒有限数值 |
| 原 DIP 签名、租户、输入流与 NATS 配置 | 与对应版本 producer 相同；启动前验证测试签名 |

数据库连接、NATS 凭据属于部署配置，不由规则包签名授权。启动检查当前数据库角色不是
superuser/BYPASSRLS，输入 Outbox 表存在并启用 FORCE RLS，输入 stream 满足精确
subject、file storage 和 PubAck 要求。验证失败不进入轮询。

每个 relay 只处理自己已验签版本的 subject，数据库行锁保持 `SKIP LOCKED`。
瞬时数据库错误只记录异常类型并重试；取消会向外传播，使未提交事务回滚。单次 relay
操作有 20 秒总超时，发布自身有 10 秒超时。签名过期时退出，待发记录保留。

SIGTERM/SIGINT 请求停止后结束当前轮次并关闭连接。测试验证了空闲时 SIGTERM 正常
退出；不宣称已经覆盖所有在途操作的优雅排空、主机重启或自动故障重启策略。

## 部署与进程级复查

先按 [版本分流与输入事务 Outbox](dip-release-routing-and-input-outbox.md) 创建 A/B 实例、
运行迁移及事务故障注入检查，再部署源 relay：

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=scripts \
  python \
  scripts/check_dip_submission_relay.py \
  --unicare <unicare-os-dir> \
  --output /tmp/my-dip-routed-outbox \
  --deps /tmp/openchs-shadow-test-deps
```

命令保留 A/B 两个源 relay；同一命令加 `--probe` 从独立进程分别提交 A/B 合成业务事务，
只写数据库，不在检查进程中调用 relay 或 NATS publish，等待外部 relay 自动送达审计。
源 relay 启动后，不要重跑手工 relay 故障注入检查；对应脚本已拒绝该竞争状态。
`check_dip_worker_rehearsal.py --stop` 会按原有归属标签一并清理新增 relay。

此前测试实例为 `/tmp/openchs-dip-final-20260919b`，当时运行组件为 **8 个容器**：
PostgreSQL、NATS、两个 HTTP、两个分组 worker、两个源输入 relay。
A 签名到 **2026-09-19 16:34:41 UTC / 北京时间 2026-09-20 00:34:41**，B 签名到
**2026-09-19 16:34:43 UTC / 北京时间 2026-09-20 00:34:43**，没有延长签名。

| 证据 | 结果 |
| --- | --- |
| relay-process-check.json | B 不处理 A 的待发记录；A 启动后恢复；SIGKILL 后在停机期间入队的 A 消息于重启后送达；B 的 SIGTERM 退出码 0，重启恢复通过 |
| relay-live-check.json | 新实例独立 A/B 事务均由外部 relay 送达，各 1 条审计；PubAck 序号 10、9、11、12 |
| fresh business submission | B 版本真实 worker 消费显式来源业务样例并写入审计：`grouped`、`SYNTHETIC-DIP-B`、`test-rehearsal.B`，查询时间 2026-09-19 15:38:40 UTC |
| relay-startup-gate-check.json | 真实 postgres 超级用户配置在开始轮询前被拒绝，进程非零退出 |
| 单元/契约测试 | 37 项、47 子测试通过；包括业务来源适配、禁用、签名/配置失败、异常脱敏、重试、取消和到期退出 |

## 真实业务写入仍需接线

SDK `dip_business_input.build_dip_case()` 和
`DIPShadowSubmitter.prepare_business_case()` 现在提供了唯一的来源适配边界。调用方
必须传入：

- 诊断、手术的原始编码、字典系统和字典版本；
- `diagnoses_complete`、`procedures_complete` 两个来源布尔值；
- 来源批次修订和原始内容 SHA-256。

空手术列表只有在来源明确声明 `procedures_complete=true` 时才允许。缺少列表但声明
不完整、大小写不一致的哈希、字典身份不匹配、非布尔完整性字段均拒绝。适配器不添加
年龄、性别、出院方式，也不把空列表解释为“没有手术”。

```python
event = producer.prepare_business_case(
    request_id=request_id,
    source={
        "encounter_id": encounter_id,
        "diagnoses": diagnosis_rows,
        "procedures": procedure_rows,
        "diagnoses_complete": diagnosis_complete,
        "procedures_complete": procedures_complete,
        "dictionary_systems": {"diagnosis": "ICD-10-CM", "procedure": "ICD-10-PCS"},
        "dictionary_versions": {"diagnosis": "2026", "procedure": "2026"},
        "source_revision": batch_revision,
        "source_content_hash": batch_sha256,
    },
)
```

命令行联调入口为 `scripts/submit_dip_business_case.py`，参数结构与上例相同，并额外
要求请求 UUID；它只返回 PubAck 入队回执，不返回分组结果。

在保留的测试部署 `/tmp/openchs-dip-final-20260919` 中，使用与测试包声明一致的
`synthetic/test` 字典身份提交了完整诊断、明确空手术列表的业务样例。B 版本真实
分组 worker 消费后写入 `dip_shadow_audit`：审计结果为 `status=grouped`、
`group=SYNTHETIC-DIP-B`、`package_revision=test-rehearsal.B`。该证据证明来源适配、
签名版本分流、HTTP 分组和审计持久化已连通；它仍是合成测试包和 `execution_mode=research`，
不代表 NHSA 真实业务写入或临床语义正确性。使用 `ICD-10-CM/ICD-10-PCS` 样例投递到
该 synthetic 包会被字典身份边界正确拒绝，不能绕过版本绑定。

适配器要求诊断列表中恰好一个 `is_primary=true`；若有手术行，也要求恰好一个
`is_primary=true`。输出转换为 OpenCHS `MedicalCase` 的主/次诊断和主/次手术字段，
不依赖列表顺序。来源修订和内容哈希写入允许的 `extensions` 命名空间，不污染核心
病例字段。完整手术且来源明确为空时，主手术为 null、次手术为空数组；不完整且没有
手术行则拒绝。

已定位 UniCareOS `NhsaMaterializationRunner.run()` 的实际提交点：policy/quality pipeline
完成后执行同步 `Session.commit()`；调用方包括 NHSA 物化 activity。现已增加可选的
`dip_submission_enqueue(session, tenant_id, source_batch_id)` 同事务钩子：仅在
pipeline `completed` 后调用，回调异常会回滚并阻止 commit；回调不得进行网络 I/O。这样
真实 producer 可以把已构造且已验签的事件通过 `DIPSubmissionOutbox.enqueue_sync()`
写入 `dip_submission_outbox`，由独立 relay 负责发布。异步 `enqueue()` 仍用于异步
调用方；两者都要求调用方提供已绑定租户的同一事务。

UniCareOS runner 回归已验证：10 项通过，包含同事务 DIP staging 成功和 staging 异常
回滚；这证明事务边界已经具备接线点，但尚未把真实 NHSA 字段映射到该回调。

NHSA materialization API 和 Temporal activity 现在也已接入该可选路径：请求可提供显式
`dip_source`，或提供包含 ORM 行及全部元数据的 `dip_rows`，同时提供 `dip_request_id`，
并设置 `DIP_NHSA_SUBMISSION_ENABLED=true` 时，activity 会构造 `DIPShadowSubmitter`
事件并交给同一事务钩子；默认未提供开关或来源时完全不接 DIP。endpoint/workflow/runner
回归为 32 项通过；API 边界还拒绝同时提交 `dip_source` 和 `dip_rows`，或缺少
`dip_request_id` 的 DIP 输入。

2026-09-19 补查发现 command dispatcher 的 `_workflow_payload()` 白名单此前没有
转发上述三个 DIP 字段，API 接收成功并不意味着 activity 能收到 DIP 输入。现已补齐
`dip_source`、`dip_rows`、`dip_request_id` 的显式透传，未携带这些字段的旧命令不新增字段。
组合回归覆盖 API → dispatcher → workflow 的实际函数调用，验证完整性布尔值、空手术
列表和请求 ID 保留，租户来自 command context，任意部署开关不进入 workflow 参数。
测试中的 command publisher、Temporal client 和 activity transport 为替身；不能据此
宣称真实 NATS → Temporal → PostgreSQL 同事务 → DIP 审计链已经完成验收。
当前来源仍必须携带完整字典身份、
完整性标记和来源哈希，activity 不从 `ScDiagnosis`/`ScProcedure` 推断这些字段。

SDK 还提供 `build_dip_source_from_rows()`，可读取 `ScDiagnosis`/`ScProcedure` 兼容的
对象属性（`diag_code`、`procedure_code`、`is_primary`、时间和排序字段），但字典系统、
字典版本、完整性标记、批次修订和 SHA-256 仍必须显式传入；缺少主项标记或来源身份会
直接拒绝。该适配器已有 6 项测试、5 个子测试通过。

`ScDiagnosis` 与 `ScProcedure` 当前也没有诊断/手术编码字典版本字段，未提供能证明
列表完整性的来源信息。真实 producer 需要从已确认来源携带这些信息；不能直接用
规则包配置替代来源字典身份，也不能把“查不到手术行”当作“确认没有手术”。

因此本次完成的是常驻源 relay、进程恢复和显式来源适配，真实 HIS/NHSA 业务写入尚未
启用 DIP 自动提交。测试没有独立业务 golden cases，也不构成正式语义审批或生产放行；
`production_ready=false` 保持不变。

## 终止无效业务输入的重试

负向演练发现 SDK 的本地字典身份检查抛出通用 `DIPGroupingError`，使同版本输入持续
重试并阻塞后续消息。现将该检查分类为携带固定安全结果的 `DIPBusinessInputError`，
reason 为 `CASE_DICTIONARY_IDENTITY_MISMATCH`。handler 将其写入结果 Outbox，只有
写入完成后 input consumer 才 ACK。HTTP 返回的 `invalid_input` 仍按既有结果契约返回。
传输错误、release 校验错误、数据库写入失败仍不 ACK；本修复不处理所有畸形信封。

2026-09-20 北京时间，在新签名实例 `/tmp/openchs-dip-terminal-20260920` 上，真实
worker 顺序处理字典错误、缺主诊断、正常合成病例；PubAck 序号为 8、9、10，结果分别
为 `invalid_input`、`invalid_input`、`grouped / SYNTHETIC-DIP-B`。三条输入各有一条
持久审计，`pending=0`、`ack_pending=0`。证据为该目录的 `terminal-input-check.json`。
SDK/handler 回归 48 项通过；OpenCHS 相关回归 19 项、25 子测试通过，1 项跳过。
这是合成包的消息恢复验证，不是 NHSA API/Temporal 全链路验收或业务 golden 裁定。

## 同步事务 PostgreSQL 验收

`scripts/check_dip_sync_outbox.py` 使用原生 psycopg2 和 SQLAlchemy `Session` 调用
`enqueue_sync()`，不使用 SQLite 或模拟数据库。先运行 `check_dip_input_outbox.py`
创建测试表，且须在启动独立 source relay 之前执行，避免故障注入与后台发布竞争：

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=scripts \
  python scripts/check_dip_sync_outbox.py \
  --unicare <unicare-os-dir> \
  --output /tmp/openchs-dip-terminal-20260920 --deps /tmp/openchs-shadow-test-deps
```

该实例的 `sync-outbox-check.json` 验证了非超级用户身份、缺少事务/租户上下文拒绝、
独立连接在提交前看不到业务行和 Outbox 行、两者同步提交/回滚、相同信封幂等及冲突
回滚业务修改。提交事件经真实 JetStream、HTTP 分组 worker 到达一条持久审计。
输入 relay 在此脚本进程内调用；业务表是合成夹具，没有执行 NHSA activity 或 Temporal。
相同信封重放通过不代表重新构造时间戳后的请求也已具备重试幂等性。

## 重建事件的事务重试

2026-09-20 补验发现：相同请求 UUID 重新调用 `prepare()` 时，生成时间戳会改变，
此前同步和异步 Outbox 均将其误判为内容冲突。现在两条入队路径在锁定已存在记录后，
先验证首次信封的完整 SHA-256，再仅对齐顶层 `timestamp`，按规范 JSON 字节比较。
病例、来源修订及哈希、版本绑定、租户、metadata 等其他字段仍必须完全一致；
布尔值与数字不视为相同内容。不会改写首次信封、哈希、投递状态或 PubAck。

`check_dip_sync_outbox.py` 已增加真实 psycopg2 同步重建、asyncpg 异步重建，以及
已投递后重建重试的验收。同一测试实例的 `sync-outbox-check.json` 记录三者通过：
首次信封保持不变，提交事件仍只有一条审计，内容冲突仍回滚业务修改。
单元回归另覆盖 metadata 改变、布尔/数字差异和已存信封哈希损坏的拒绝路径。

此验收只覆盖时间戳变化，不代表 trace metadata 变化也被允许；直接 NATS publish
仍要求保留并重发首次信封。NHSA activity 的真实执行及 Temporal 调度尚未验收，
业务事务仍是合成夹具，`production_ready=false`。

## 真实 NHSA activity 的 PostgreSQL 事务验收

后续新增 `scripts/check_nhsa_activity_postgres.py`，直接执行现有
`materialize_nhsa_batch`，经过真实 CanonicalTransformer、governed pipeline、
materializer、worker Session 和 DIP staging callback。没有替换 activity、runner、
转换器或数据库；故障仅通过 SQLAlchemy `before_commit` 监听器注入。

```bash
PYTHONDONTWRITEBYTECODE=1 \
  python scripts/check_nhsa_activity_postgres.py \
  --unicare <unicare-os-dir> \
  --output /tmp/openchs-dip-terminal-20260920
```

脚本先核对 Docker 演练归属及数据库 URL，再使用已有固定镜像运行；管理连接仅负责
演练建表和授权，activity 使用非 superuser、非 BYPASSRLS 角色。NHSA 表来自真实 ORM
metadata，并开启测试租户 RLS；**不代表目标环境正式迁移已验收**。

该实例 `nhsa-activity-check.json` 的最终运行 `status=passed`，请求 UUID 为
`69d0be8c-a991-4127-9d4f-988d7eb56d9e`，记录如下证据：

- person、encounter、pipeline run、source links 与 DIP Outbox 的 `xmin` 同属一个事务。
  故障事务为 `834`，成功重试事务为 `835`。
- 写入后、提交前，独立连接看不到新增业务记录与 Outbox；注入提交故障后均回滚。
- 同 UUID 重试成功，新增 1 person、1 encounter、2 links、1 pipeline run 和 1 Outbox。
- 已提交请求重放保持首次信封、hash、status、attempts，不新增 person、encounter、
  links 或 Outbox；每次执行仍新增 1 条 pipeline run。
- 重放时改变 activity 入参的外层 correlation/trace metadata，Outbox 保持不变。
  这不允许修改已构造 DIP 信封的 metadata，也不证明 Temporal transport 的身份稳定性。
- 同 UUID 修改来源修订，并同时修改住院天数，引发冲突；业务表逐行摘要与首次 Outbox
  均保持不变，证明业务更新没有残留。

报告绑定 activity、runner、materializer、SDK Outbox 和验收脚本的 SHA-256。
此项已把原有合成业务表验证推进到真实 NHSA activity 的物化路径，但 Bronze/DIP 输入
仍为合成夹具，Policy 使用 `off` 模式，字典映射表未载入真实业务映射。
本脚本不驱动 API、command dispatcher、Temporal server 或下游 relay，因此不宣称这些
新生成请求已经到达持久 DIP 审计。Temporal 超时/重试/进程恢复、真实来源字段提供方、
独立 golden、审批和部署授权仍待验收，`production_ready=false`。

## Temporal NHSA worker 直接验收

2026-09-20 使用固定 `temporalio/auto-setup:1.25.2` 和隔离 PostgreSQL Temporal
history 启动真实 server；另以 `unicare/data-api:latest` 挂载当前 checkout 运行
`worker.py nhsa_materialization`，task queue 为
`data-api-nhsa-materialization-queue`。worker 日志确认 Temporal `127.0.0.1:32825`
与 NATS `127.0.0.1:32824` 均连接成功。

`scripts/check_nhsa_temporal.py` 的探针已实际提交 `NhsaMaterializationWorkflow`，
报告保存于 `/tmp/temporal-report.json`：workflow
`nhsa-temporal-probe-52aa685473` 完成，activity 返回 `status=completed`、
`committed=true`、`upserted=2`、`linked=2`。同一 workflow ID 使用
`WorkflowIDReusePolicy.REJECT_DUPLICATE` 再次提交，真实 Temporal 返回
`WorkflowAlreadyStartedError`，证明 workflow 级幂等边界生效。

直接带 `dip_source` 的 Temporal 调用被真实 worker 拒绝为
`TestReleaseError: DIP test release verification failed`，因为演练环境没有签名
release registry 配置。这是安全的 fail-closed 结果；此前 PostgreSQL activity 验收已
覆盖 DIP staging，当前 Temporal 探针因此只验证 workflow→activity→业务物化。

API→NATS command dispatcher→Temporal→activity→source Outbox→JetStream→DIP audit
的完整链路仍未通过。报告明确保持 `retry_request_uuid_verified=false`、
`source_outbox_verified=false`、`trace_metadata_stability_verified=false`，并继续保持
`production_ready=false`。

## 带签名测试 release 的 Temporal→DIP 链路

2026 年 9 月 20 日重新创建了有效期至 `2026-09-20T01:15:13Z` 的测试签名 release，
并启动固定 Temporal `1.25.2`、真实 `data-api-nhsa-materialization-worker`、DIP
submission relay 和 JetStream。报告为
`/tmp/openchs-nhsa-chain-20260920/temporal-dip-chain-check.json`。

真实 workflow `nhsa-temporal-probe-04081bf51c` 的结果为 `completed`、`committed=true`、
`upserted=2`、`linked=2`。显式 `dip_request_id`
`06080af3-ee58-405f-816d-bdc253fe3428` 在 activity 同事务写入后由 relay 投递，Outbox
状态为 `delivered`、`attempts=1`，有有效 PubAck，并在 `dip_shadow_audit` 中出现一条
`causation_id` 相同的持久记录。此前同一 workflow ID 重放仍返回
`WorkflowAlreadyStartedError`。

这一轮首次证明 Temporal activity → DIP source Outbox → JetStream → 持久审计的真实测试
链路。测试仍使用合成 Bronze/DIP 输入和 `production_ready=false` 的签名 registry；
API HTTP → NATS command dispatcher 尚未加入本次运行。

报告明确保留 `temporal_activity_retry_uuid_verified=false` 与
`trace_metadata_stability_verified=false`：本次只证明同一 workflow ID 的重复提交拒绝，
没有人为制造 activity 超时后进程恢复，也没有比较 Temporal retry attempt 的请求 UUID
和 trace metadata。因此不能把它当作完整生产放行证据。

后续新增 `scripts/check_nhsa_http_chain.py`，通过监听 localhost 的最小 FastAPI host
运行真实 NHSA router、依赖、NATS JetStream command consumer、ThinCommandDispatcher
和 SDK TemporalClient。该 host 不包含生产鉴权 middleware。脚本要求同时核对源
PubAck、JetStream 消息原文、消费 ACK、非特权租户事务中的审计及工作流历史。

本次 HTTP 调用确实启动 workflow
`data-api-dip_rehearsal_a4665e65-data-nhsa-materialize-submit-cd6617f1-6d4d-4139-b3a0-d8902cbcebbc`，
但 activity 最终于 `2026-09-20T12:39:58Z` 失败，已晚于测试签名到期时间。
`nhsa-http-workflow-history.json` 记录 `TestReleaseError` 和
`RETRY_STATE_MAXIMUM_ATTEMPTS_REACHED`；`nhsa-http-chain-check.json` 为 `status=failed`、
`end_to_end_passed=false`。这不覆盖真实事务失败后的成功重试或进程恢复。

## 有效签名下的 HTTP 全链路与 Temporal 恢复（2026-09-20）

本轮已完成四个场景，最终报告：
`/tmp/openchs-nhsa-chain-20260920/recovery-20260920T130048Z-71adfb/report.json`。
报告 SHA-256 为 `5eff46497df461f7924c14450ec3b2c9843292bc117d75760017083ac49d71c1`。
新测试签名有效期至 `2026-09-20T14:00:48Z`；四项均在 `13:00:58Z` 至 `13:01:35Z`
之间完成，没有跳过签名、放宽过期检查或延用过期 registry。

| 场景 | Temporal activity attempts | DIP request UUID | 源 PubAck sequence | 持久审计条数 |
| --- | --- | --- | --- | --- |
| 正常 HTTP 全链路 | 1 | `87899974-1034-4319-a5f7-fcf335edf0ab` | 21 | 1 |
| 写入后、提交前抛错并回滚 | 1 → 2 | `932cdd3c-841e-4a72-a85b-668538bbb246` | 22 | 1 |
| activity 超时后重试 | 1 → 2 | `321cd432-8ab6-4d5b-9130-072985315218` | 23 | 1 |
| PostgreSQL 已提交、Temporal 未收到完成回报时退出进程 | 1 → 2 | `65573e93-c1ba-40f7-bb9b-0819080a2b8d` | 24 | 1 |

四项均走真实 localhost HTTP → NHSA router → NATS JetStream command consumer →
ThinCommandDispatcher → SDK TemporalClient → 已注册 NHSA workflow/activity → PostgreSQL
源 Outbox → 独立 relay → JetStream → DIP worker → OpenCHS HTTP → 持久审计。
验收使用非 superuser、非 BYPASSRLS 角色，在显式租户事务中读取数据库；不仅查看
`delivered`，还按 PubAck sequence 读取 JetStream 原文并核对首次信封、hash、DIP 消费 ACK
和 command ACK。输出必须为测试包 `SYNTHETIC-DIP-A`。

故障通过演练专用 interceptor 和 SQLAlchemy `before_commit` observer 注入，未替换
真实 activity、workflow、runner 或物化器。正常和事务回滚场景保留原始 600 秒超时；
超时与崩溃场景仅在测试 worker 中把 start-to-close 调成 8 秒，重试策略仍为原始策略。
Temporal 历史确认第二次 attempt 的前次失败分别为 `RuntimeError` 或
`TIMEOUT_TYPE_START_TO_CLOSE`。崩溃场景在真实 commit 后 `os._exit(86)`，监督进程
记录退出并重启同一容器，随后真实服务端超时触发第二次 activity。

### 实际发现并修复的 trace 重试冲突

修复前的复现证据保留于 `recovery-20260920T125703Z-cc8f87`。UUID、payload hash、
workflow/run/activity ID 均稳定，但真实 OTEL TracingInterceptor 在重试中创建新的 span，
`build_event_envelope()` 自动把它写入 `metadata.traceparent`。已提交 Outbox 原来仅允许
timestamp 变化，导致重试抛 `ValueError`，即使首次事件已投递并产生审计，workflow 仍失败。

SDK `unicare_sdk/data/semantics/dip_submission_outbox.py` 的 `_same_request()` 现在先验证
已存完整信封 SHA-256，再在比较副本中对齐 timestamp 和 W3C `traceparent`/`tracestate`。
不更新首次信封、hash、投递状态或 PubAck；病例、来源修订、内容哈希、release、租户、
correlation/causation ID、其他 metadata（含 baggage）仍严格比较。
同步和异步入队共用这一比较函数。

修复后真实 attempts 的 UUID 和 payload hash 一致，有效 OTEL span 不同。崩溃恢复的
第二次执行前，首次 Outbox 已是 `delivered`；恢复后整条读取回执（信封、hash、status、
PubAck sequence）保持相同，没有第二条事件或审计。每次物化执行仍生成独立 pipeline run，
因此该场景有两条成功 run 记录，不应宣称所有业务执行记录都是 exactly-once。
相关提交、relay、来源适配和签名回归共 28 项通过；另核对四份 Temporal history，
确认全部 workflow 完成、实际 attempt 数及前次失败类型。

### 重跑入口及适用边界

```bash
PYTHONDONTWRITEBYTECODE=1 \
  python scripts/run_nhsa_recovery_rehearsal.py \
  --output /tmp/openchs-nhsa-chain-20260920 \
  --unicare <unicare-os-dir> \
  --temporal-container dip-rehearsal-temporal-chain
```

入口要求现有、带相同归属 label 的 PostgreSQL/NATS/Temporal 与 OpenCHS HTTP 演练实例，
以及已建立的 NHSA 表和 DIP migration。它在独立 evidence 子目录生成新的测试签名，
停止旧 worker 以避免竞争，启动标准 worker registry、独立 relay/DIP worker 与验收客户端。
每次执行保留按 attempt 分开的 trace、事务观察记录、命令、工作流 history、日志、源码
hash 和总报告；结束后停止本次启动的进程容器，保留基础设施和数据供读取复核。

本次修正了 HTTP 测试源的字典身份：旧夹具把 `ICD-10-CM/ICD-10-PCS` 投递给
`synthetic/test` 包，虽然可产生审计，却不能证明成功分组。当前夹具明确使用
`synthetic/test`，未从临床数据推断版本或完整性，也没有修改真实来源适配逻辑。

本项是合成输入的真实执行与恢复验收。HTTP host 是加载真实 router 的最小 FastAPI
实例，不包含生产鉴权 middleware；Policy 为 `off`，NHSA 表来自 ORM metadata + 测试 RLS，
不是目标环境正式迁移或临床审批。测试专用签名不是生产授权，真实来源字段提供方、
独立业务 golden、语义/临床审批和目标环境部署证据仍未闭环，`production_ready=false`。
